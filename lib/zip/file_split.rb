# frozen_string_literal: true

require 'digest'

module Zip
  module FileSplit # :nodoc:
    MAX_SEGMENT_SIZE = 3_221_225_472
    MIN_SEGMENT_SIZE = 65_536
    DATA_BUFFER_SIZE = 8192
    SPLIT_SIGNATURE_SIZE = 4
    SPLIT_STATE_FILE_SUFFIX = '.split_state'
    SPLIT_TEMP_FILE_SUFFIX = '.tmp'

    def get_segment_size_for_split(segment_size)
      segment_size.clamp(MIN_SEGMENT_SIZE, MAX_SEGMENT_SIZE)
    end

    def get_partial_zip_file_name(zip_file_name, partial_zip_file_name)
      unless partial_zip_file_name.nil?
        partial_zip_file_name = zip_file_name.sub(
          /#{::File.basename(zip_file_name)}\z/,
          partial_zip_file_name + ::File.extname(zip_file_name)
        )
      end
      partial_zip_file_name ||= zip_file_name
      partial_zip_file_name
    end

    # Calculates how many segments are needed to hold the archive. The first
    # segment starts with the four byte split signature, so its data capacity
    # is `segment_size - SPLIT_SIGNATURE_SIZE` and the signature has to be
    # accounted for when planning the segment boundaries.
    def get_segment_count_for_split(zip_file_size, segment_size)
      remaining = zip_file_size + SPLIT_SIGNATURE_SIZE
      count = 0
      while remaining.positive?
        remaining -= segment_size
        count += 1
      end
      count
    end

    def put_split_signature(szip_file, segment_size)
      signature_packed = [SPLIT_FILE_SIGNATURE].pack('V')
      szip_file << signature_packed
      segment_size - signature_packed.size
    end

    #
    # Writes a single segment by streaming the matching slice of the source
    # archive into it. The segment is written to a temporary file first and
    # only renamed into place once it is complete, so a failed run can never
    # leave a truncated segment behind under the final name.
    #
    def save_splited_part(
      zip_file, partial_zip_file_name, zip_file_size,
      szip_file_index, segment_size, segment_count
    )
      segment_capacity = planned_segment_capacity(
        zip_file_size, zip_file.pos, szip_file_index, segment_size
      )
      segment_file_name = segment_name(partial_zip_file_name, szip_file_index)
      ::File.open(temp_segment_name(segment_file_name), 'wb') do |szip_file|
        if szip_file_index == 1
          segment_capacity = put_split_signature(szip_file, segment_size)
        end
        chunk_bytes = 0
        until chunk_bytes == segment_capacity || zip_file.eof?
          segment_bytes_left = segment_capacity - chunk_bytes
          buffer_size        = [segment_bytes_left, DATA_BUFFER_SIZE].min
          chunk              = zip_file.read(buffer_size)
          chunk_bytes += chunk.bytesize
          szip_file << chunk
          # Info for track splitting
          if block_given?
            yield segment_count, szip_file_index, chunk_bytes, segment_capacity
          end
        end
      end
      ::File.rename(temp_segment_name(segment_file_name), segment_file_name)
    end

    # Splits an archive into parts with segment size.
    #
    # If a previous run failed, the run resumes from the first segment that
    # was not fully written and verified: complete segments are kept, while
    # truncated segments and the segments following them are rewritten. The
    # resume only continues while the source archive is unchanged (same size
    # and content digest), otherwise the previous segments are discarded and
    # the archive is split from scratch.
    #
    # The optional block is called for every chunk written with
    # `(segment_count, segment_index, chunk_bytes, segment_capacity)`, where
    # `segment_capacity` is the number of source bytes carried by the current
    # segment (excluding the signature of the first segment).
    def split(
      zip_file_name, segment_size: MAX_SEGMENT_SIZE,
      delete_original: true, partial_zip_file_name: nil, &block
    )
      raise Error, "File #{zip_file_name} not found" unless ::File.exist?(zip_file_name)
      raise Errno::ENOENT, zip_file_name unless ::File.readable?(zip_file_name)

      zip_file_size = ::File.size(zip_file_name)
      segment_size  = get_segment_size_for_split(segment_size)
      return if zip_file_size <= segment_size - SPLIT_SIGNATURE_SIZE

      segment_count = get_segment_count_for_split(zip_file_size, segment_size)
      ::Zip::File.open(zip_file_name) {} # Check for correct zip structure.
      partial_zip_file_name =
        get_partial_zip_file_name(zip_file_name, partial_zip_file_name)
      state_file_name = state_name(partial_zip_file_name)
      discard_temporary_segments(partial_zip_file_name)

      source_digest = digest_file(zip_file_name)
      completed_segments = resume_from_state(
        state_file_name, zip_file_name, zip_file_size, segment_size,
        segment_count, partial_zip_file_name, source_digest
      )

      state = {
        source_digest: source_digest,
        zip_file_size: zip_file_size,
        segment_size: segment_size,
        segment_count: segment_count,
        partial_zip_file_name: partial_zip_file_name,
        completed_segments: completed_segments
      }
      write_split_state(state_file_name, **state)

      write_remaining_segments(
        state_file_name, zip_file_name, partial_zip_file_name,
        zip_file_size, segment_size, segment_count,
        completed_segments, state, &block
      )

      FileUtils.rm_f(state_file_name)
      ::File.delete(zip_file_name) if delete_original
      segment_count
    end

    private

    def resume_from_state(
      state_file_name, zip_file_name, zip_file_size, segment_size,
      segment_count, partial_zip_file_name, source_digest
    )
      state = load_split_state(state_file_name)
      if resumable_state?(
        state, zip_file_size, segment_size,
        segment_count, partial_zip_file_name, source_digest
      )
        verified_segments(
          state, partial_zip_file_name, zip_file_name, segment_size
        )
      else
        discard_split_artifacts(partial_zip_file_name)
        0
      end
    end

    def write_remaining_segments(
      state_file_name, zip_file_name, partial_zip_file_name,
      zip_file_size, segment_size, segment_count,
      completed_segments, state, &block
    )
      ::File.open(zip_file_name, 'rb') do |zip_file|
        (1..segment_count).each do |segment_index|
          next if segment_index <= completed_segments

          zip_file.seek(source_offset(segment_index, segment_size))
          save_splited_part(
            zip_file, partial_zip_file_name, zip_file_size,
            segment_index, segment_size, segment_count, &block
          )
          write_split_state(
            state_file_name, **state,
            completed_segments: segment_index
          )
        end
      end
    end

    def segment_name(partial_zip_file_name, segment_index)
      "#{partial_zip_file_name}.#{format('%03d', segment_index)}"
    end

    def temp_segment_name(segment_file_name)
      "#{segment_file_name}#{SPLIT_TEMP_FILE_SUFFIX}"
    end

    def state_name(partial_zip_file_name)
      "#{partial_zip_file_name}#{SPLIT_STATE_FILE_SUFFIX}"
    end

    # Number of source bytes the segment at the current read position has to
    # carry. The first segment gives up four bytes for the split signature.
    def planned_segment_capacity(
      zip_file_size, source_position, segment_index, segment_size
    )
      remaining = zip_file_size - source_position
      capacity = segment_size
      capacity -= SPLIT_SIGNATURE_SIZE if segment_index == 1
      [remaining, capacity].min
    end

    # Read position in the source archive where the given segment starts.
    def source_offset(segment_index, segment_size)
      return 0 if segment_index == 1

      ((segment_index - 1) * segment_size) - SPLIT_SIGNATURE_SIZE
    end

    def digest_file(file_name)
      Digest::SHA256.file(file_name).hexdigest
    end

    def load_split_state(state_file_name)
      return {} unless ::File.exist?(state_file_name)

      state = {}
      ::File.foreach(state_file_name) do |line|
        key, value = line.chomp.split('=', 2)
        state[key] = value
      end
      state
    rescue SystemCallError
      {}
    end

    def write_split_state(state_file_name, **state)
      temp_name = "#{state_file_name}#{SPLIT_TEMP_FILE_SUFFIX}"
      ::File.open(temp_name, 'wb') do |file|
        state.each { |key, value| file.puts "#{key}=#{value}" }
      end
      ::File.rename(temp_name, state_file_name)
    end

    def resumable_state?(
      state, zip_file_size, segment_size,
      segment_count, partial_zip_file_name, source_digest
    )
      state['source_digest'] == source_digest &&
        state['zip_file_size'] == zip_file_size.to_s &&
        state['segment_size'] == segment_size.to_s &&
        state['segment_count'] == segment_count.to_s &&
        state['partial_zip_file_name'] == partial_zip_file_name
    end

    # Verifies the segments recorded as complete in the state against the
    # source archive and returns the count of consecutive segments, starting
    # at the first one, that are complete and byte for byte correct.
    def verified_segments(
      state, partial_zip_file_name, zip_file_name, segment_size
    )
      claimed = state['completed_segments'].to_i
      verified = 0
      ::File.open(zip_file_name, 'rb') do |source|
        (1..claimed).each do |segment_index|
          break unless segment_matches?(
            segment_name(partial_zip_file_name, segment_index),
            source, segment_index, segment_size
          )

          verified = segment_index
        end
      end
      verified
    end

    def segment_matches?(segment_file_name, source, segment_index, segment_size)
      return false unless ::File.exist?(segment_file_name)

      source.seek(source_offset(segment_index, segment_size))
      ::File.open(segment_file_name, 'rb') do |segment|
        if segment_index == 1 &&
           segment.read(SPLIT_SIGNATURE_SIZE) != [SPLIT_FILE_SIGNATURE].pack('V')
          return false
        end

        until segment.eof?
          chunk = segment.read(DATA_BUFFER_SIZE)
          return false unless source.read(chunk.bytesize) == chunk
        end
      end
      true
    rescue SystemCallError
      false
    end

    # Removes every artifact left by a previous, non resumable run: complete
    # segments, truncated temporary segments and the state file itself.
    def discard_split_artifacts(partial_zip_file_name)
      Dir.glob("#{partial_zip_file_name}.*").each do |file_name|
        ::File.delete(file_name)
      rescue SystemCallError
        nil
      end
    end

    # Removes the temporary file of a segment that was still being written
    # when a previous run failed (and therefore never became a segment).
    def discard_temporary_segments(partial_zip_file_name)
      Dir.glob("#{partial_zip_file_name}.*#{SPLIT_TEMP_FILE_SUFFIX}").each do |file_name|
        ::File.delete(file_name)
      rescue SystemCallError
        nil
      end
    end
  end
end
