# frozen_string_literal: true

require "digest"
require "tempfile"

class Shrine
  # Raised by restorable mirroring when the main object has been replaced by
  # another generation since the mirroring information was captured.
  class MirrorChanged < Error
  end

  module Plugins
    # Documentation can be found on https://shrinerb.com/docs/plugins/mirroring
    module Mirroring
      # Key under which the content digest of the generation is stored on the
      # main UploadedFile and carried along in the mirroring information.
      MIRROR_DIGEST_KEY = "mirror_digest"

      def self.configure(uploader, **opts)
        uploader.opts[:mirroring] ||= { upload: true, delete: true }
        uploader.opts[:mirroring].merge!(opts)

        fail Error, ":mirror option is required for mirroring plugin" unless uploader.opts[:mirroring][:mirror]
      end

      module ClassMethods
        def mirrors(storage_key = nil)
          if storage_key
            mirrors = opts[:mirroring][:mirror][storage_key]

            fail Error, "no mirrors registered for storage #{storage_key.inspect}" unless mirrors

            Array(mirrors)
          else
            opts[:mirroring][:mirror]
          end
        end

        def restorable_mirroring?
          opts[:mirroring][:restorable]
        end

        def mirror_upload_block(&block)
          if block
            opts[:mirroring][:upload_block] = block
          else
            opts[:mirroring][:upload_block]
          end
        end

        def mirror_delete_block(&block)
          if block
            opts[:mirroring][:delete_block] = block
          else
            opts[:mirroring][:delete_block]
          end
        end

        def mirror_upload?
          opts[:mirroring][:upload]
        end

        def mirror_delete?
          opts[:mirroring][:delete]
        end
      end

      module InstanceMethods
        # Mirrors upload to other mirror storages.
        def upload(io, mirror: true, **)
          wrapped_io = restorable_mirror_io(io, mirror)

          file = super(wrapped_io || io, **)

          if wrapped_io
            file.metadata[Mirroring::MIRROR_DIGEST_KEY] = wrapped_io.finalize_digest
            wrapped_io.prepare_for_replay
          end

          file.trigger_mirror_upload(**) if mirror
          file
        ensure
          wrapped_io&.close_after_upload
        end

        private

        # Wraps the incoming IO in restorable mode so the generation digest
        # can be captured while the main object is written and the same
        # content can be replayed for each mirror afterwards.
        def restorable_mirror_io(io, mirror)
          return unless mirror
          return unless self.class.restorable_mirroring?
          return unless self.class.mirrors[storage_key]

          Mirroring::MirroringIO.wrap(io)
        end
      end

      module FileMethods
        # Mirrors upload if mirrors are defined. Calls mirror block if
        # registered, otherwise mirrors synchronously.
        def trigger_mirror_upload(**)
          return unless shrine_class.mirrors[storage_key] && shrine_class.mirror_upload?

          if shrine_class.mirror_upload_block
            mirror_upload_background(**)
          else
            mirror_upload(**)
          end
        end

        # Calls mirror upload block.
        def mirror_upload_background(**)
          fail Error, "mirror upload block is not registered" unless shrine_class.mirror_upload_block

          if shrine_class.restorable_mirroring?
            shrine_class.mirror_upload_block.call(self, mirroring_info, **)
          else
            shrine_class.mirror_upload_block.call(self, **)
          end
        end

        # Uploads the file to each mirror storage. In restorable mode it
        # uploads only to mirrors that haven't been confirmed for this
        # generation, and returns serializable mirroring information that
        # describes the generation and the pending mirrors.
        def mirror_upload(**)
          return restorable_mirror_upload(**) if restorable_mode?

          previously_opened = opened?

          each_mirror do |mirror|
            rewind if opened?

            shrine_class.upload(self, mirror, **, location: id, close: false, action: :mirror)
          end
        ensure
          if !restorable_mode? && opened? && !previously_opened
            close
            @io = nil
          end
        end

        # Serializable information about the current generation and the
        # mirrors that still haven't received a confirmed write. Suitable for
        # enqueueing into background jobs.
        def mirroring_info
          fail Error, "restorable mirroring is not enabled" unless shrine_class.restorable_mirroring?

          ensure_mirror_digest!

          {
            "file"             => data,
            MIRROR_DIGEST_KEY  => mirror_digest,
            "pending_mirrors"  => pending_mirrors.map(&:to_s),
            "confirmed_mirrors" => confirmed_mirrors.map(&:to_s),
          }
        end

        # Completes mirror writes described by the given mirroring
        # information. Before reading the main object it verifies that the
        # main object still represents the generation captured in the
        # mirroring information, raising Shrine::MirrorChanged otherwise.
        # Only mirrors that are still pending for the generation are written.
        def mirror_restore(info, **)
          fail Error, "restorable mirroring is not enabled" unless shrine_class.restorable_mirroring?

          info         = normalize_mirroring_info(info)
          generation   = info[MIRROR_DIGEST_KEY]
          current      = current_mirror_digest

          if current.nil? || current != generation
            fail MirrorChanged, "main object #{id.inspect} on #{storage_key.inspect} has changed since mirroring was triggered"
          end

          already_confirmed = confirmed_mirrors + info["confirmed_mirrors"].map(&:to_sym)
          targets           = info["pending_mirrors"].map(&:to_sym) - already_confirmed

          upload_to_mirrors(targets, **)
        end

        # Mirrors that have received a confirmed write for the generation
        # represented by this UploadedFile instance.
        def confirmed_mirrors
          @confirmed_mirrors ||= []
        end

        # Mirrors that still haven't received a confirmed write for the
        # generation represented by this UploadedFile instance.
        def pending_mirrors
          shrine_class.mirrors(storage_key) - confirmed_mirrors
        end

        def restorable_mode?
          shrine_class.restorable_mirroring?
        end

        # Mirrors delete to other mirror storages.
        def delete(mirror: true)
          result = super()
          trigger_mirror_delete if mirror
          result
        end

        # Mirrors delete if mirrors are defined. Calls mirror block if
        # registered, otherwise mirrors synchronously.
        def trigger_mirror_delete
          return unless shrine_class.mirrors[storage_key] && shrine_class.mirror_delete?

          if shrine_class.mirror_delete_block
            mirror_delete_background
          else
            mirror_delete
          end
        end

        # Calls mirror delete block.
        def mirror_delete_background
          fail Error, "mirror delete block is not registered" unless shrine_class.mirror_delete_block

          shrine_class.mirror_delete_block.call(self)
        end

        # Deletes the file from each mirror storage.
        def mirror_delete
          each_mirror do |mirror|
            self.class.new(id: id, storage: mirror).delete
          end
        end

        private

        # Performs mirroring in restorable mode: reads the generation digest
        # from the persisted main object, uploads only to pending mirrors and
        # records each confirmed write.
        def restorable_mirror_upload(**)
          ensure_mirror_digest!

          upload_to_mirrors(pending_mirrors, **)

          mirroring_info
        end

        # Uploads the main object to the given mirror storages, opening the
        # source once and making sure every mirror receives the full content
        # even when the underlying stream can only be read sequentially.
        def upload_to_mirrors(mirrors, **)
          previously_opened = opened?

          open unless opened?

          source = MirroringIO.wrap(io)
          first_failure = nil

          begin
            mirrors.each do |mirror|
              source.prepare_for_replay

              begin
                shrine_class.upload(source, mirror, **, location: id, close: false, action: :mirror)
              rescue => error
                # Keep replicating to the healthy mirrors; the pending mirror
                # can be retried later from the mirroring information.
                first_failure ||= error
                next
              end

              confirmed_mirrors << mirror unless confirmed_mirrors.include?(mirror)
            end
          ensure
            source&.close
          end

          raise first_failure if first_failure

          mirrors
        ensure
          if opened? && !previously_opened
            close
            @io = nil
          end
        end

        # Digest of the generation represented by this UploadedFile instance.
        def mirror_digest
          metadata[MIRROR_DIGEST_KEY]
        end

        # Digest of the content currently stored under the main object's id.
        # This is read from storage, so it always reflects the live
        # generation even when this instance was deserialized from a job.
        def current_mirror_digest
          if opened?
            # Reuse the already-open IO without disturbing its lifecycle, so
            # a user-opened file stays open after mirroring.
            digest_from_io(io)
          else
            open { |io| digest_from_io(io) }
          end
        end

        def digest_from_io(io)
          if MirroringIO.rewindable_io?(io)
            MirroringIO.digest(io)
          else
            # A sequential source cannot be rewound, so buffer it into a
            # replayable copy while the digest is accumulated.
            buffered = MirroringIO.new(io)
            begin
              buffered.prepare_for_replay
              buffered.mirror_digest
            ensure
              buffered.close
            end
          end
        end

        def ensure_mirror_digest!
          return if mirror_digest

          metadata[MIRROR_DIGEST_KEY] = current_mirror_digest
        end

        def normalize_mirroring_info(info)
          info = info.transform_keys(&:to_s) if info.keys.any? { |key| key.is_a?(Symbol) }

          info["pending_mirrors"]   = Array(info["pending_mirrors"]).map(&:to_s)
          info["confirmed_mirrors"] = Array(info["confirmed_mirrors"]).map(&:to_s)

          fail Error, "mirroring information is missing the generation digest" unless info[MIRROR_DIGEST_KEY]

          info
        end

        # Iterates over mirror storages.
        def each_mirror(&block)
          mirrors = shrine_class.mirrors(storage_key)
          mirrors.map(&block)
        end
      end

      # Wraps an IO object so that its full content can be replayed for every
      # mirror storage and a digest of the generation can be captured. A
      # rewindable source is rewound directly; a sequential (non-rewindable)
      # source is copied into a Tempfile while it is being read, and every
      # subsequent mirror reads from that Tempfile, so no mirror can lose
      # bytes because an earlier mirror consumed the input.
      class MirroringIO
        CHUNK_SIZE = 16 * 1024

        attr_reader :mirror_digest

        # Returns nil for a plain rewindable IO when restorable mirroring
        # doesn't require buffering, otherwise returns a wrapping instance.
        def self.wrap(io)
          return nil if io.is_a?(self)

          new(io)
        end

        # Calculates the digest of the given rewindable IO and restores its
        # reading position afterwards.
        def self.digest(io)
          digest = Digest::SHA256.new

          if rewindable_io?(io)
            io.rewind
            while (chunk = io.read(CHUNK_SIZE, String.new))
              digest.update(chunk)
            end
            io.rewind
          else
            while (chunk = io.read(CHUNK_SIZE, String.new))
              digest.update(chunk)
            end
          end

          digest.hexdigest
        end

        def initialize(io)
          @source   = io
          @io       = io
          @digest   = Digest::SHA256.new
          @buffered = !rewindable?(io)
          @source_closed = false

          if @buffered
            @tempfile  = Tempfile.new(["shrine-mirror", ".bin"], binmode: true)
            @finalized = false
          else
            @finalized = true
          end
        end

        # Reads through the wrapped IO, accumulating the digest and, for a
        # sequential source, copying the bytes into the replay Tempfile.
        def read(length = nil, buffer = nil)
          if @buffered && @finalized
            return @tempfile.read(length, buffer)
          end

          chunk = @io.read(length, buffer)

          if chunk
            @digest.update(chunk)
            @tempfile.write(chunk) if @buffered
          end

          chunk
        end

        # Rewinds to the beginning of the content so the next mirror can
        # read the full generation.
        def prepare_for_replay
          if @buffered
            drain unless @finalized
            @tempfile.rewind
          else
            @io.rewind
          end

          0
        end
        alias rewind prepare_for_replay

        def eof?
          @io.eof?
        end

        def size
          @io.size if @io.respond_to?(:size)
        end

        # Shrine's core upload closes the IO after writing the main object.
        # Mirroring still needs to replay the content, so while mirroring is
        # in progress this only finalizes the buffered copy without closing
        # the underlying source. The source is closed once, by
        # #close_after_upload, preserving Shrine's existing closing contract.
        def close
          prepare_for_replay if @buffered && !@finalized
        end

        # Called once the main upload has consumed the source. After this
        # point the digest is frozen and the wrapper behaves as a regular
        # rewindable IO for the mirror uploads.
        def close_after_upload
          if @buffered && !@finalized
            prepare_for_replay
          end

          finalize_digest
        ensure
          close_source

          if @tempfile && !@tempfile.closed?
            @tempfile.close!
            @tempfile = nil
          end
        end

        # Freezes and returns the generation digest. Safe to call multiple
        # times; the digest is only computed once.
        def finalize_digest
          @mirror_digest ||= @digest.hexdigest
        end

        def respond_to_missing?(name, include_private = false)
          @io.respond_to?(name, include_private) || super
        end

        def method_missing(name, *arguments, &block)
          @io.send(name, *arguments, &block)
        end

        private

        # Closes the original source exactly once, regardless of how many
        # times the wrapper itself was closed during the upload/mirror flow.
        def close_source
          return if @source_closed

          @source.close if @source.respond_to?(:close)
          @source_closed = true
        end

        # Detects whether the IO can actually be rewound. Some sequential
        # streams expose a #rewind method that raises when called, so merely
        # checking #respond_to? isn't sufficient.
        def self.rewindable_io?(io)
          return false unless io.respond_to?(:rewind)

          position = io.pos if io.respond_to?(:pos)
          io.rewind
          io.seek(position) if position
          true
        rescue StandardError
          false
        end

        def rewindable?(io)
          self.class.rewindable_io?(io)
        end

        # Reads any remaining bytes of a sequential source, finalizes the
        # Tempfile and switches reads to the buffered copy.
        def drain
          until @io.eof?
            chunk = @io.read(CHUNK_SIZE, String.new)
            break if chunk.nil? || chunk.empty?

            @digest.update(chunk)
            @tempfile.write(chunk)
          end

          finalize_buffering
        end

        def finalize_buffering
          return if @finalized

          @tempfile.flush
          @tempfile.rewind
          @io            = @tempfile
          @finalized     = true
          @mirror_digest = @digest.hexdigest
        end
      end
    end

    register_plugin(:mirroring, Mirroring)
  end
end
