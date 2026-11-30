#!/usr/bin/env ruby
# frozen_string_literal: true

# =============================================================================
# chunked_io_readpartial_diagnostic.rb
#
# Standalone diagnostic for migrating fixed-length Down::ChunkedIO#read loops
# to #readpartial loops. It exercises ONLY the public Down::ChunkedIO entry
# points (new / read / readpartial / rewind / seek / eof? / pos / close /
# rewindable?) against a fully controlled enumerator, and records:
#
#   * every chunk the source yields, the end-of-enumerator event and every
#     cleanup event (the enumerator's own ensure block + the :on_close hook),
#   * for every read call: byte position before/after, returned bytes and
#     their encoding, whether the caller-supplied reuse buffer is still the
#     returned object, and how many times the enumerator advanced during it,
#   * the difference between a cache-boundary short read, inter-chunk empty
#     data, and a short read that actually coincides with source exhaustion.
#
# The probe never pulls from the source itself: it only snapshots the source
# event log around calls into the public ChunkedIO API. All advancement is
# caused by ChunkedIO internals (construction / fill_chunk / fill_until).
#
# Run from the repository root:
#
#     ruby tools/chunked_io_readpartial_diagnostic.rb
#
# No Bundler, network access or development gems are required; the only
# dependency outside the standard library is lib/down/chunked_io.rb.
# Exit status is 0 when every built-in expectation holds, 1 otherwise.
# =============================================================================

require_relative "../lib/down/chunked_io"

# On Windows the console may not default to UTF-8; keep Chinese output intact.
STDOUT.set_encoding(Encoding::UTF_8) if STDOUT.respond_to?(:set_encoding)

module ChunkedIODiagnostic
  # ---------------------------------------------------------------------------
  # A controlled enumerator. Every interaction with the source becomes an
  # immutable event record, so diagnostic snapshots cannot disturb it.
  #
  # Chunks are yielded frozen: Down must duplicate/copy bytes internally, so
  # after the ChunkedIO is closed the original chunk objects must be byte and
  # encoding identical to what was handed in.
  # ---------------------------------------------------------------------------
  class InstrumentedSource
    attr_reader :chunks, :events

    # @param chunks [Array<String>] raw (typically binary) chunk contents
    # @param label  [String] label used in event output
    def initialize(chunks, label:)
      @chunks = chunks
      @label  = label
      @events = []
      @seq    = 0
    end

    # The enumerator handed to Down::ChunkedIO.new(chunks: ...).
    def enumerator
      source = self
      Enumerator.new do |yielder|
        begin
          source.chunks.each_with_index do |chunk, index|
            source.record(:yield, index: index, bytes: chunk.b, bytesize: chunk.bytesize,
                                  encoding: chunk.encoding)
            yielder.yield chunk.frozen? ? chunk : chunk.dup.freeze
          end
        ensure
          # Runs both at natural exhaustion and when ChunkedIO#close
          # terminates the fiber; the order relative to :on_close is observed.
          source.record(:enumerator_ensure)
        end
      end
    end

    # The :on_close hook handed to Down::ChunkedIO.
    def on_close
      source = self
      -> { source.record(:on_close) }
    end

    # Passive observation: reading the log never resumes the fiber.
    def snapshot
      {
        yields:    @events.count { |e| e[:type] == :yield },
        ended:     @events.any? { |e| e[:type] == :enumerator_ensure },
        on_closed: @events.count { |e| e[:type] == :on_close },
        last_seq:  @events.last&.dig(:seq) || 0,
      }
    end

    def record(type, **details)
      @events << details.merge(type: type, seq: (@seq += 1), label: @label)
    end
  end

  # One recorded read-style operation against the public ChunkedIO API.
  Observation = Struct.new(
    :call, :pos_before, :pos_after, :result, :result_bytes, :result_encoding,
    :short, :requested, :buffer_same_object, :buffer_after, :buffer_encoding,
    :yields_before, :yields_after, :advances, :ended_during, :closed_during,
    :exception, keyword_init: true
  )
  # ---------------------------------------------------------------------------
  # The probe: wraps a Down::ChunkedIO and snapshots the source around each
  # public call. It has no private-API access and never calls the enumerator.
  # ---------------------------------------------------------------------------
  class Probe
    attr_reader :io, :source, :observations, :name

    def initialize(source, rewindable:, name:, encoding: nil)
      @source       = source
      @name         = name
      @observations = []
      kwargs = { chunks: source.enumerator, on_close: source.on_close, rewindable: rewindable }
      kwargs[:encoding] = encoding if encoding
      before = source.snapshot
      @io = Down::ChunkedIO.new(**kwargs)
      after = source.snapshot
      @observations << Observation.new(
        call: "ChunkedIO.new(rewindable: #{rewindable})",
        pos_before: nil, pos_after: safe_pos(@io), result: nil,
        result_bytes: nil, result_encoding: nil, short: nil, requested: nil,
        buffer_same_object: nil, buffer_after: nil, buffer_encoding: nil,
        yields_before: before[:yields], yields_after: after[:yields],
        advances: after[:yields] - before[:yields],
        ended_during: after[:ended] && !before[:ended],
        closed_during: after[:on_closed] > before[:on_closed],
        exception: nil,
      )
    end

    # readpartial(maxlen) / readpartial(maxlen, outbuf)
    def readpartial(maxlen, outbuf = nil)
      label = "readpartial(#{maxlen}#{", outbuf" if outbuf})"
      observe(label, maxlen, outbuf) do |buf|
        if buf.nil? then @io.readpartial(maxlen) else @io.readpartial(maxlen, buf) end
      end
    end

    # read(length) / read(length, outbuf) / read
    def read(length = nil, outbuf = nil)
      label = "read(#{length || "nil"}#{", outbuf" if outbuf})"
      observe(label, length, outbuf) do |buf|
        if length.nil?
          @io.read
        elsif buf.nil?
          @io.read(length)
        else
          @io.read(length, buf)
        end
      end
    end

    def rewind
      observation = rewind_observation
      raise IOError, observation.exception if observation.exception

      0
    end

    # Like #rewind but keeps the raised error inside the observation record,
    # so the failure mode of a non-rewindable instance can be asserted.
    def rewind_observation
      before = @source.snapshot
      pos_before = safe_pos(@io)
      error = nil
      begin
        @io.rewind
      rescue => e
        error = e
      end
      after = @source.snapshot
      plain_event("rewind", pos_before, safe_pos(@io), before, after, error).tap do |obs|
        @observations << obs
      end
    end

    def eof?
      before = @source.snapshot
      value = @io.eof?
      after = @source.snapshot
      @observations << plain_event("eof?", safe_pos(@io), safe_pos(@io), before, after, nil,
                                   note: "=> #{value.inspect}")
      value
    end

    def close
      before = @source.snapshot
      pos_before = safe_pos(@io)
      @io.close
      after = @source.snapshot
      @observations << plain_event("close", pos_before, nil, before, after, nil)
      after
    end

    private

    def observe(label, requested, outbuf)
      before     = @source.snapshot
      pos_before = safe_pos(@io)
      exception  = nil
      result     =
        begin
          yield(outbuf)
        rescue EOFError, IOError => e
          exception = e
          nil
        end
      pos_after = safe_pos(@io)
      after = @source.snapshot

      Observation.new(
        call: label,
        pos_before: pos_before,
        pos_after: pos_after,
        result: result,
        result_bytes: result&.bytes,
        result_encoding: result&.encoding,
        requested: requested,
        short: result && requested ? result.bytesize < requested : nil,
        buffer_same_object: outbuf.nil? ? nil : result.equal?(outbuf),
        buffer_after: outbuf&.dup,
        buffer_encoding: outbuf&.encoding,
        yields_before: before[:yields],
        yields_after: after[:yields],
        advances: after[:yields] - before[:yields],
        ended_during: after[:ended] && !before[:ended],
        closed_during: after[:on_closed] > before[:on_closed],
        exception: exception && "#{exception.class}: #{exception.message}",
      ).tap { |o| @observations << o }
    end

    def plain_event(label, pos_before, pos_after, before, after, error, note: nil)
      Observation.new(
        call: note ? "#{label} #{note}" : label,
        pos_before: pos_before, pos_after: pos_after, result: nil,
        result_bytes: nil, result_encoding: nil, short: nil, requested: nil,
        buffer_same_object: nil, buffer_after: nil, buffer_encoding: nil,
        yields_before: before[:yields], yields_after: after[:yields],
        advances: after[:yields] - before[:yields],
        ended_during: after[:ended] && !before[:ended],
        closed_during: after[:on_closed] > before[:on_closed],
        exception: error && "#{error.class}: #{error.message}",
      )
    end

    def safe_pos(io)
      io.pos
    rescue IOError
      nil
    end
  end
  # ---------------------------------------------------------------------------
  # Independent UTF-8 boundary parser. It does NOT trust ChunkedIO's chunking:
  # bytes are accumulated and characters are emitted only when a complete
  # leading-byte sequence is present, proving that reassembly must happen on
  # the byte stream, never by decoding a single readpartial return.
  # ---------------------------------------------------------------------------
  class Utf8BoundaryReassembler
    def initialize
      @pending = String.new(encoding: Encoding::BINARY)
      @characters = []
      @boundaries = [] # byte offsets at which complete characters ended
    end

    # @param fragment [String] a binary-encoded partial read
    def push(fragment)
      @pending << fragment.b
      loop do
        needed = char_byte_length(@pending)
        break if needed.nil?            # leading byte incomplete: wait for more
        break if @pending.bytesize < needed

        char = @pending.byteslice(0, needed)
        @characters << char.force_encoding(Encoding::UTF_8)
        @boundaries << @boundaries.last.to_i + needed
        @pending = @pending.byteslice(needed, @pending.bytesize - needed) ||
                   String.new(encoding: Encoding::BINARY)
      end
    end

    def finish
      raise "incomplete UTF-8 sequence left over: #{@pending.bytes.inspect}" unless @pending.empty?

      @characters.join
    end

    attr_reader :characters, :boundaries

    private

    def char_byte_length(buffer)
      return nil if buffer.empty?

      byte = buffer.getbyte(0)
      return 1 if byte < 0x80
      return 2 if byte >= 0xC2 && byte <= 0xDF
      return 3 if byte >= 0xE0 && byte <= 0xEF
      return 4 if byte >= 0xF0 && byte <= 0xF4

      raise "invalid UTF-8 leading byte: 0x#{byte.to_s(16).upcase}"
    end
  end

  class CheckFailed < StandardError; end

  module Assertions
    def check(condition, message)
      raise CheckFailed, "ASSERTION FAILED: #{message}" unless condition

      @checks_passed += 1
    end

    def check_equal(expected, actual, message)
      check(expected == actual, "#{message} (expected #{expected.inspect}, got #{actual.inspect})")
    end
  end

  class Report
    include Assertions

    BAR = "=" * 96
    RULE = "-" * 96

    def initialize
      @checks_passed = 0
    end

    attr_reader :checks_passed

    def section(title)
      puts
      puts BAR
      puts title
      puts BAR
      yield
    end

    def source_timeline(source)
      puts "Source event timeline (#{source.events.size} events):"
      source.events.each do |e|
        detail =
          case e[:type]
          when :yield
            "yield ##{e[:index]} #{e[:bytes].inspect} (#{e[:bytesize]} B, #{e[:encoding]})"
          when :enumerator_ensure then "enumerator ensure block ran"
          when :on_close          then "on_close callback ran"
          end
        puts format("  seq=%02d  %-18s %s", e[:seq], e[:type], detail)
      end
    end

    def observation_table(observations)
      header = format(
        "%-30s %7s %7s %-14s %-6s %-6s %-5s %-7s %s",
        "call", "pBefore", "pAfter", "return bytes", "enc", "short?", "adv", "buf===", "events during op"
      )
      puts header
      puts RULE
      observations.each do |o|
        events = []
        events << "+#{o.advances} yield(s)" if o.advances && o.advances > 0
        events << "enumerator ended" if o.ended_during
        events << "on_close fired" if o.closed_during
        events << o.exception if o.exception
        returned =
          if o.result_bytes
            "#{o.result_bytes.inspect} #{o.result&.bytesize}B"
          elsif o.buffer_after
            "outbuf=#{o.buffer_after.inspect}"
          else
            "-"
          end
        row = format(
          "%-30s %7s %7s %-14s %-6s %-6s %-5s %-7s %s",
          o.call,
          o.pos_before.inspect,
          o.pos_after.inspect,
          returned,
          o.result_encoding ? short_enc(o.result_encoding) : (o.buffer_encoding ? short_enc(o.buffer_encoding) : "-"),
          o.short.nil? ? "-" : o.short.to_s,
          o.advances.inspect,
          o.buffer_same_object.nil? ? "-" : o.buffer_same_object.to_s,
          events.join("; ").empty? ? "-" : events.join("; "),
        )
        puts row
      end
    end

    def short_read_diagnosis(o, all_yields = [])
      # Annotate every data-returning observation that is either short or that
      # moved the source, so empty-data crossings are visible even when the
      # request length happened to be fully satisfied.
      return unless o.result && (o.short || o.advances.positive?)

      length_note = o.short ? "returned #{o.result.bytesize} of #{o.requested} bytes" :
                              "returned all #{o.result.bytesize} requested byte(s)"
      reason =
        if o.ended_during || o.closed_during
          "SOURCE-ENDED: the enumerator reached its end inside this operation"
        elsif o.advances.zero?
          "CACHE-BOUNDARY: zero source steps; only buffered bytes were available"
        else
          crossed = all_yields[(o.yields_before)...(o.yields_after)]
          empty_steps = crossed.count { |e| e[:bytesize].zero? }
          data_steps  = crossed.count { |e| e[:bytesize].positive? }
          if empty_steps.positive? && data_steps.zero?
            "EMPTY-DATA: #{empty_steps} source step(s) crossed only 0-byte chunks"
          elsif empty_steps.positive?
            "EMPTY-DATA + PREFETCH: crossed #{empty_steps} empty chunk(s) and pre-read " \
              "#{data_steps} data chunk(s) while serving the current bytes"
          else
            "CHUNK-SIZE PREFETCH: pre-read a data chunk smaller than maxlen"
          end
        end
      puts "    -> #{o.call} #{length_note}: #{reason}"
    end

    def short_enc(enc)
      enc == Encoding::BINARY ? "BINARY" : enc.name
    end
  end
end
# =============================================================================
# Scenario driver
# =============================================================================
class DiagnosticRunner
  include ChunkedIODiagnostic::Assertions

  CHUNKS_BASIC = ["ab", "", "cde", "fg"].map(&:b).freeze
  # "a" + EURO SIGN (E2 82 AC) + "x" + LATIN SMALL LETTER E WITH ACUTE (C3 A9)
  CHUNKS_MULTIBYTE = ["a\xE2\x82".b, "".b, "\xACx\xC3".b, "\xA9".b].freeze
  EXPECTED_MULTIBYTE = "a\u{20AC}x\u{E9}".dup.force_encoding(Encoding::UTF_8).freeze

  def initialize
    @checks_passed = 0
    @report = ChunkedIODiagnostic::Report.new
  end

  def run
    puts "Down::ChunkedIO read -> readpartial migration diagnostic"
    puts "Ruby #{RUBY_VERSION} (#{RUBY_ENGINE}); Down::ChunkedIO from #{File.expand_path("../lib/down/chunked_io.rb", __dir__)}"

    scenario_a_readpartial
    scenario_a_read
    scenario_b_multibyte
    scenario_c_rewind_replay
    scenario_d_non_rewindable
    scenario_e_leading_empty_chunks
    scenario_f_empty_data_short_read
    conclusions

    puts
    puts "All #{@checks_passed + @report.checks_passed} built-in checks passed."
    true
  rescue ChunkedIODiagnostic::CheckFailed => e
    warn
    warn e.message
    false
  end

  private

  # ---- Scenario A1: ab / "" / cde / fg through readpartial -----------------
  def scenario_a_readpartial
    @report.section("Scenario A1  rewindable ChunkedIO, READPARTIAL loop on #{CHUNKS_BASIC.map(&:inspect)}") do
      source = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_BASIC.map(&:dup), label: "A1-rp")
      probe = ChunkedIODiagnostic::Probe.new(source, rewindable: true, name: "A1-rp")

      probe.read(1)                                      # first byte
      probe.readpartial(3)                               # cache boundary short read
      probe.readpartial(3)                               # pulls the next chunk
      probe.readpartial(3)                               # source-ended short read "fg"
      probe.eof?
      buf = "reuse-buffer".dup
      begin
        probe.readpartial(3, buf)                        # true EOF: EOFError, outbuf emptied
      rescue EOFError
      end
      probe.read(3, buf.dup)                             # read at EOF returns nil, outbuf emptied
      probe.close

      @report.source_timeline(source)
      puts
      @report.observation_table(probe.observations)
      puts
      probe.observations.each { |o| @report.short_read_diagnosis(o, source.events.select { |e| e[:type] == :yield }) }
      assert_basic_parity(source, probe)
      assert_source_immutable(source)
    end
  end

  # ---- Scenario A2: same chunks, same first byte, but read(3) --------------
  def scenario_a_read
    @report.section("Scenario A2  rewindable ChunkedIO, FIXED-LENGTH READ loop on the same chunks") do
      source = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_BASIC.map(&:dup), label: "A2-read")
      probe = ChunkedIODiagnostic::Probe.new(source, rewindable: true, name: "A2-read")

      probe.read(1)
      probe.read(3)                                      # crosses the empty chunk: fill_until prefetch
      probe.read(3)                                      # source-ended short read
      probe.eof?
      buf = "reuse-buffer".dup
      probe.read(3, buf)                                 # nil at EOF, buffer emptied
      probe.close

      @report.source_timeline(source)
      puts
      @report.observation_table(probe.observations)
      puts
      probe.observations.each { |o| @report.short_read_diagnosis(o, source.events.select { |e| e[:type] == :yield }) }
      assert_basic_parity(source, probe)
      assert_source_immutable(source)

      # Cross-scenario contrast: both loops reassemble the identical byte stream.
      reassembled = reassemble_with(CHUNKS_BASIC, :readpartial)
      check_equal(CHUNKS_BASIC.join, reassembled, "readpartial loop reassembles source bytes")
      check_equal(reassemble_with(CHUNKS_BASIC, :read), reassembled,
                  "read loop and readpartial loop produce identical bytes")
    end
  end

  # ---- Scenario B: multibyte characters split across chunks ----------------
  def scenario_b_multibyte
    @report.section("Scenario B  multibyte characters crossing chunk boundaries: #{CHUNKS_MULTIBYTE.map(&:inspect)}") do
      [true, false].each do |rewindable|
        [:readpartial, :read].each do |mode|
          label = "B-#{mode}-#{rewindable}"
          source = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_MULTIBYTE.map(&:dup), label: label)
          probe = ChunkedIODiagnostic::Probe.new(source, rewindable: rewindable,
                                                 name: label, encoding: "utf-8")
          fragments = []
          loop do
            piece = mode == :readpartial ? probe.readpartial(2) : probe.read(2)
            break if piece.result.nil?

            fragments << piece.result
          end
          probe.eof?
          probe.close

          puts "#{mode} loop (rewindable=#{rewindable}) returned #{fragments.size} fragments:"
          fragments.each_with_index do |f, i|
            per_call = f.dup.force_encoding(Encoding::UTF_8).valid_encoding?
            puts format("  fragment %d: %-12s %s  valid_utf8_if_decoded_alone=%s",
                        i, f.inspect, f.encoding, per_call)
          end

          invalid_alone = fragments.reject { |f| f.dup.force_encoding(Encoding::UTF_8).valid_encoding? }
          check(invalid_alone.any?,
                "#{mode}/rewindable=#{rewindable}: at least one fragment is invalid UTF-8 on its own " \
                "(proving per-return decoding is unsafe)")

          reassembler = ChunkedIODiagnostic::Utf8BoundaryReassembler.new
          fragments.each { |f| reassembler.push(f) }
          decoded = reassembler.finish
          check_equal(EXPECTED_MULTIBYTE.bytes, fragments.map(&:b).join.bytes,
                      "#{mode}/rewindable=#{rewindable}: reassembled bytes match the source bytes")
          check_equal(EXPECTED_MULTIBYTE, decoded,
                      "#{mode}/rewindable=#{rewindable}: boundary parser reconstructs the same string")
          check_equal(true, decoded.valid_encoding?,
                      "#{mode}/rewindable=#{rewindable}: reconstructed string is valid UTF-8")
          assert_source_immutable(source)
          puts
        end
      end
    end
  end
  # ---- Scenario C: rewind replay inside already-cached ranges --------------
  def scenario_c_rewind_replay
    @report.section("Scenario C  rewindable instance: replay cached ranges, then continue to source EOF") do
      source = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_BASIC.map(&:dup), label: "C-rewind")
      probe = ChunkedIODiagnostic::Probe.new(source, rewindable: true, name: "C-rewind")

      probe.read(2)                 # consumes "ab"; cached range now holds bytes 0..1
      pre_rewind_snapshot = source.snapshot
      probe.rewind                  # back inside the cached range; source must not move
      post_rewind_snapshot = source.snapshot
      check_equal(pre_rewind_snapshot[:yields], post_rewind_snapshot[:yields],
                  "rewind performs zero source steps")

      probe.readpartial(2)          # replay purely from cache: "ab", zero advancement
      cached = probe.observations.last
      check_equal(0, cached.advances, "cached replay advances the enumerator 0 steps")
      check_equal("ab".b, cached.result.b, "cached replay returns the original bytes")

      probe.readpartial(3)          # "cde" from cache (already prefetched at construction)
      probe.readpartial(3)          # source-ended short read "fg"; ensure + on_close fire here
      ending = probe.observations.last
      check_equal(true, ending.short, "final readpartial is a short read")
      check_equal(true, ending.ended_during, "enumerator ends during the final short read")
      check_equal(true, ending.closed_during, "on_close fires during the final short read")

      probe.eof?
      buf = "tail-buffer".dup
      begin
        probe.readpartial(2, buf)
      rescue EOFError
      end
      check_equal("", buf, "readpartial at true EOF empties the reuse buffer")
      check_equal(Encoding::UTF_8, buf.encoding, "readpartial preserves the buffer encoding at EOF")
      check_equal(nil, probe.read(2, "x".dup).result, "read(length) at true EOF returns nil")

      probe.rewind                  # replay still possible after natural exhaustion
      check_equal("abcdefg".b, probe.read(nil).result.b, "full replay after EOF returns every byte")
      probe.close
      @report.source_timeline(source)
      puts
      @report.observation_table(probe.observations)
    end
  end

  # ---- Scenario D: non-rewindable parity and rewind failure ----------------
  def scenario_d_non_rewindable
    @report.section("Scenario D  non-rewindable instance: position/result parity and rewind failure") do
      bytes_run = lambda do |rewindable|
        label = "D-#{rewindable}"
        source = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_BASIC.map(&:dup), label: label)
        probe = ChunkedIODiagnostic::Probe.new(source, rewindable: rewindable, name: label)
        collected = []
        probe.read(1).then { |o| collected << o.result }
        probe.read(3).then { |o| collected << o.result }
        # The next readpartial hits a cache boundary (StringIO/tempfile edge):
        # it returns only "e", which must be looped on rather than treated as EOF.
        loop do
          obs = probe.readpartial(3)
          collected << obs.result
          break if obs.ended_during
        end
        positions = probe.observations.map(&:pos_after).compact
        eof = probe.eof?
        probe.close
        [collected.join, positions, eof, source]
      end

      rew_bytes, rew_pos, rew_eof, rew_source = bytes_run.call(true)
      non_bytes, non_pos, non_eof, non_source = bytes_run.call(false)

      check_equal(rew_bytes.b, non_bytes.b, "rewindable and non-rewindable return identical bytes")
      check_equal(rew_pos, non_pos, "rewindable and non-rewindable report identical byte positions")
      check_equal(rew_eof, non_eof, "both reach eof? at the same point")
      check_equal(7, non_pos.last, "final position equals total source size (7 bytes)")

      source = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_BASIC.map(&:dup), label: "D-norewind")
      probe = ChunkedIODiagnostic::Probe.new(source, rewindable: false, name: "D-norewind")
      probe.read(1)
      rewind_obs = probe.rewind_observation
      check(rewind_obs.exception && rewind_obs.exception.start_with?("IOError"),
            "rewind on non-rewindable ChunkedIO raises IOError (#{rewind_obs.exception.inspect})")
      check_equal(1, rewind_obs.pos_after, "failed rewind leaves the byte position untouched")
      seek_error = begin
        probe.io.seek(0)
        nil
      rescue Errno::ESPIPE => e
        e
      end
      check(seek_error.is_a?(Errno::ESPIPE), "seek on non-rewindable ChunkedIO raises Errno::ESPIPE")
      check_equal("bcdefg".b, probe.read(nil).result.b, "forward reading still yields the remaining bytes")
      probe.close
      @report.observation_table(probe.observations)
      assert_source_immutable(source)
      assert_source_immutable(non_source)
      assert_source_immutable(rew_source)
    end
  end

  # ---- Scenario E: leading empty chunks and the construction prefetch ------
  def scenario_e_leading_empty_chunks
    @report.section("Scenario E  leading/interspersed empty chunks are skipped but still advance the source") do
      chunks = ["", "", "ab", "", "cde", "fg", ""].map(&:b)
      source = ChunkedIODiagnostic::InstrumentedSource.new(chunks, label: "E-empty")
      probe = ChunkedIODiagnostic::Probe.new(source, rewindable: true, name: "E-empty")

      construction = probe.observations.first
      check_equal(3, construction.advances,
                  "construction advances through 2 empty yields until the first non-empty chunk")
      check_equal("ab".b, probe.readpartial(10).result.b, "first readpartial returns the first non-empty chunk")
      check_equal("cde".b, probe.readpartial(10).result.b, "empty chunk between data chunks is invisible to reads")
      check_equal("fg".b, probe.readpartial(10).result.b,
                  "trailing data still arrives after skipped empties")
      probe.close
      check_equal(chunks.size, source.events.count { |e| e[:type] == :yield },
                  "every chunk, including empties, appears in the source timeline")
      @report.source_timeline(source)
      puts
      @report.observation_table(probe.observations)
      assert_source_immutable(source)
    end
  end

  # ---- Scenario F: cache-boundary vs. empty-data vs. source-ended shorts ----
  def scenario_f_empty_data_short_read
    @report.section("Scenario F  the three short-read origins isolated under readpartial") do
      yields_of = ->(src) { src.events.select { |e| e[:type] == :yield } }

      # --- F1: pure cache-boundary short read (zero source steps) -----------
      # Construction prefetches "ab"; a one-byte read leaves "b" cached, and
      # because a non-empty successor chunk is already known, the next
      # readpartial serves the cached remainder without resuming the source.
      source1 = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_BASIC.map(&:dup), label: "F1-cache")
      probe1 = ChunkedIODiagnostic::Probe.new(source1, rewindable: true, name: "F1-cache")
      probe1.read(1)
      cache_edge = probe1.readpartial(3)
      check_equal(0, cache_edge.advances, "F1 cache-boundary short read performs zero source steps")
      check_equal("b".b, cache_edge.result.b, "F1 serves only the cached remainder")
      probe1.close

      # --- F2: empty-data crossing (source steps over 0-byte chunks) --------
      # After "ab" is served, the store is empty and two empty yields separate
      # it from "cde"; readpartial's fill loop must resume the source, walk
      # both empty chunks and pre-read the data chunk before returning.
      chunks_f2 = ["ab", "", "", "cde"].map(&:b)
      source2 = ChunkedIODiagnostic::InstrumentedSource.new(chunks_f2, label: "F2-empty")
      probe2 = ChunkedIODiagnostic::Probe.new(source2, rewindable: true, name: "F2-empty")
      # The first readpartial serves "ab" and, within the same call, resumes
      # the source so a non-empty successor chunk is known: it walks the two
      # 0-byte yields and pre-reads "cde". This is the empty-data crossing.
      crossing = probe2.readpartial(2)
      check_equal(3, crossing.advances, "F2 first readpartial advances over two empty yields and one data chunk")
      crossed = yields_of.call(source2)[(crossing.yields_before)...(crossing.yields_after)]
      check_equal(["", "", "cde"], crossed.map { |e| e[:bytes] },
                  "F2 crossed yields are exactly the empty run plus the next data chunk")
      check_equal(0, crossed[0..1].sum { |e| e[:bytesize] },
                  "F2 empty chunks move the source while adding zero bytes")
      check_equal("ab".b, crossing.result.b, "F2 the returned bytes are the buffered chunk, not the pre-read one")
      check_equal(false, crossing.short, "F2 the crossing call itself fully satisfies its 2-byte request")
      follow = probe2.readpartial(5)        # successor now cached: zero steps, cache-edge short read
      check_equal(0, follow.advances, "F2 the pre-read successor is later served with zero source steps")
      check_equal("cde".b, follow.result.b, "F2 data behind the empty run is delivered intact")
      check_equal(true, follow.short, "F2 the follow-up is short of maxlen but is not truncation")
      probe2.close

      # --- F3: source-ended short read (end/cleanup inside the operation) ---
      source3 = ChunkedIODiagnostic::InstrumentedSource.new(CHUNKS_BASIC.map(&:dup), label: "F3-eof")
      probe3 = ChunkedIODiagnostic::Probe.new(source3, rewindable: true, name: "F3-eof")
      probe3.read(5)                        # consumes through "cde"
      terminal = probe3.readpartial(5)     # only "fg" remains, then the fiber ends
      check_equal("fg".b, terminal.result.b, "F3 returns the final two bytes")
      check_equal(true, terminal.ended_during, "F3 enumerator ends inside the terminal call")
      check_equal(true, terminal.closed_during, "F3 on_close fires inside the terminal call")
      eof_obs = probe3.readpartial(1)
      check(eof_obs.exception && eof_obs.exception.start_with?("EOFError"),
            "F3 the follow-up readpartial raises EOFError (#{eof_obs.exception.inspect})")
      check_equal(true, probe3.eof?, "F3 eof? confirms the source has ended")
      probe3.close

      [source1, source2, source3].each { |src| @report.source_timeline(src); puts }
      @report.observation_table(probe1.observations + probe2.observations + probe3.observations)
      puts
      probe1.observations.each { |o| @report.short_read_diagnosis(o, yields_of.call(source1)) }
      probe2.observations.each { |o| @report.short_read_diagnosis(o, yields_of.call(source2)) }
      probe3.observations.each { |o| @report.short_read_diagnosis(o, yields_of.call(source3)) }
      assert_source_immutable(source1)
      assert_source_immutable(source2)
      assert_source_immutable(source3)
    end
  end
  # ---- Helpers -------------------------------------------------------------
  def reassemble_with(chunks, mode)
    source = ChunkedIODiagnostic::InstrumentedSource.new(chunks.map(&:dup), label: "reassemble-#{mode}")
    io = Down::ChunkedIO.new(chunks: source.enumerator, on_close: source.on_close, rewindable: true)
    buffer = String.new(encoding: Encoding::BINARY)
    loop do
      piece =
        if mode == :readpartial
          io.readpartial(64) rescue nil
        else
          io.read(64)
        end
      break if piece.nil?

      buffer << piece.b
    end
    io.close
    buffer
  end

  def assert_basic_parity(source, probe)
    yields = source.events.count { |e| e[:type] == :yield }
    check_equal(CHUNKS_BASIC.size, yields, "the enumerator yielded exactly the declared chunks")
    check_equal(true, source.events.any? { |e| e[:type] == :enumerator_ensure },
                "enumerator ensure block executed by exhaustion or close")
    check_equal(1, source.events.count { |e| e[:type] == :on_close },
                "on_close fired exactly once")
    check_equal(7, probe.observations.map(&:pos_after).compact.last,
                "the final observed position is the full 7-byte size")
    successful_buffer_obs = probe.observations.select { |o| !o.buffer_same_object.nil? && o.result }
    check(successful_buffer_obs.all? { |o| o.buffer_same_object },
          "every successful outbuf call returns the same string object it was given")
    eof_buffer_obs = probe.observations.select { |o| !o.buffer_same_object.nil? && o.result.nil? }
    check(eof_buffer_obs.all? { |o| o.buffer_after == "" },
          "every EOF outbuf call empties the reuse buffer instead of returning it")
  end

  def assert_source_immutable(source)
    yield_events = source.events.select { |e| e[:type] == :yield }
    # A probe may close before the enumerator is exhausted, so only chunks
    # that were actually yielded can be compared against their originals.
    check(yield_events.size <= source.chunks.size,
          "no more yields than declared chunks (#{source.events.first&.dig(:label)})")
    indices = yield_events.map { |e| e[:index] }
    check_equal(indices, indices.uniq, "each source chunk is yielded at most once")
    yield_events.each do |event|
      original = source.chunks[event[:index]]
      check_equal(original.b, event[:bytes],
                  "source chunk #{event[:index]} bytes unchanged after use")
      check_equal(original.encoding, event[:encoding],
                  "source chunk #{event[:index]} encoding unchanged after use")
    end
  end

  # ---- Final migration guidance, derived strictly from the observations ----
  def conclusions
    @report.section("Conclusions: how to read the observations and migrate safely") do
      puts <<~GUIDE
        1. CLASSIFY A SHORT READ (return.bytesize < requested) FROM THE EVENT WINDOW:
           * CACHE BOUNDARY  -> advances == 0 and no end event. readpartial only served bytes
             already buffered; another readpartial will pull more. Never treat this as truncation.
           * INTER-CHUNK EMPTY DATA -> advances > 0 and the crossed yields (visible in the source
             timeline) are 0-byte chunks; the source moved but the accumulated content length did
             not. The current call may still fully satisfy a small request (Scenario F2), so the
             signal is the event window, not merely the returned length.
           * SOURCE ENDED -> :enumerator_ensure / :on_close fire inside the same operation.
             The follow-up readpartial raises EOFError and read(length) returns nil; eof? is true.
             Only this case is a genuine terminal short read.

        2. readpartial vs fixed-length read, as observed on identical instances:
           * read(length) runs fill_until and may advance the source several times in ONE call to
             satisfy the length; it returns short only at real EOF (then nil on the next call).
           * readpartial never crosses beyond what is readily buffered to fill maxlen: a short
             return is normal and must be accumulated in a loop whose exit is EOFError, not length.
           * Both return BINARY-encoded bytes regardless of the ChunkedIO encoding; a reused outbuf
             keeps its own encoding and is the same object on success, and is emptied ("") at EOF.

        3. PREFETCH HAPPENS BEFORE DOWNSTREAM CONSUMPTION:
           * Construction itself advances the source to the first non-empty chunk (skipping empties),
             and read/fill logic stays one chunk ahead so EOF can be detected. In the traces the
             enumerator ensure block and on_close already fire during the last data-returning call,
             i.e. backend connection cleanup can be scheduled before the caller has consumed the
             final bytes from its buffer. Do not equate "on_close ran" with "the caller finished".

        4. MULTIBYTE SAFETY:
           * Individual readpartial returns can split a UTF-8 character and are invalid when decoded
             alone. Accumulate bytes and decode only at boundaries (see Utf8BoundaryReassembler);
             readpartial and read loops then reconstruct the byte-identical, valid string.

        5. REWIND SEMANTICS:
           * rewindable: rewind/seek move inside the anonymous tempfile cache with zero source
             steps; replay after natural EOF still works.
           * rewindable: false: the store is a StringIO that discards read bytes; rewind raises
             IOError ("this Down::ChunkedIO is not rewindable"), seek raises Errno::ESPIPE, and the
             byte position and forward results still match the rewindable instance.

        VERIFIABLE MIGRATION CHECKLIST FOR A CALLER:
          [ ] Loop on readpartial(maxlen, outbuf) until EOFError; never stop on bytesize < maxlen.
          [ ] Treat read(length) returning nil / readpartial raising EOFError as the only EOF signal.
          [ ] Assert outbuf.equal?(returned_string) on success and outbuf == "" after EOF.
          [ ] Decode the joined byte stream, never a single fragment; reuse the boundary parser here.
          [ ] If rewind is used, require rewindable? == true; otherwise assert IOError/ESPIPE instead.
          [ ] Correlate any "truncation" alarm with the source event window (advances/end/on_close)
              using this tool before flagging a backend cut.
      GUIDE

      puts <<~GUIDE_CN
        中文结论（以上表中观测为依据）:
        1. 如何判定一次短读的来源：
           * 缓存边界：adv=0 且无结束事件（A1 的 "b"、F1 的 "b"），再调一次 readpartial 即可取到后续数据，
             绝不能记为后端截断；
           * 块间空数据：adv>0 但跨过的是空块（F2 中连续两个 0 字节 yield），累计内容长度不变而源已经前进；
           * 源已结束：同一操作窗口内出现 enumerator_ensure/on_close（A1/A2/C/F3 的最后一次数据读取），
             随后 readpartial 抛 EOFError、read(length) 返回 nil、eof? 为 true，这才是终结性短读。
        2. 预读为何早于下游消费：构造 ChunkedIO 时源就已前进到首个非空块，读取过程始终保持“领先一块”，
           因此最后一次返回数据的调用里清理事件已经发生；on_close 触发只代表枚举器结束，
           不代表调用方已经消费完缓冲区。把“不足 maxlen”一律当截断的告警会在第 1 类和第 2 类上误报。
        3. 可验证的迁移判断：用本工具在受控枚举器上跑通 EOFError 退出、outbuf 同一性与清空、
           字节流边界重组、rewind 成功/失败四条断言后，再把定长 read 循环替换为 readpartial 循环；
           迁移后短读次数会增加，但字节序列、最终位置和 EOF 信号必须与旧实现逐项一致。
      GUIDE_CN
    end
  end
end

success = DiagnosticRunner.new.run
exit(success ? 0 : 1)