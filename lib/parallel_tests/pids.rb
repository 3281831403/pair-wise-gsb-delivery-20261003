# frozen_string_literal: true
require 'json'
require 'securerandom'
require 'tempfile'
require 'fileutils'

module ParallelTests
  # Append-only, inter-process safe registry of worker identities.
  #
  # Each registration is an event carrying a unique token and a monotonic
  # sequence. Revocations reference the exact registration token they target,
  # so a pid that gets reused by a later run is never confused with an older
  # generation and a stale writer cannot overwrite another writer's update.
  class Pids
    Registration = Struct.new(:token, :pid, :seq, keyword_init: true)

    attr_reader :file_path

    def initialize(file_path)
      @file_path = file_path
      @owned_tokens = {}
      @known_pids = {}
    end

    def add(pid)
      pid = pid.to_i
      with_lock do
        state = read_state
        token = SecureRandom.hex(16)
        record = {
          'seq' => state.next_seq,
          'op' => 'add',
          'pid' => pid,
          'token' => token
        }
        append_record(record, state)
        @owned_tokens[token] = true
        @known_pids[pid] = true
        record
      end
    end

    def delete(pid, token: nil)
      pid = pid.to_i
      with_lock do
        state = read_state
        registration = resolve_registration(state, pid, token)
        return false unless registration

        record = {
          'seq' => state.next_seq,
          'op' => 'delete',
          'pid' => pid,
          'token' => "del-#{SecureRandom.hex(16)}",
          'ref' => registration.token
        }
        append_record(record, state)
        true
      end
    end

    def count
      read_state.registrations.count
    end

    def all
      read_state.registrations.map(&:pid)
    end

    def registrations
      read_state.registrations.dup
    end

    # Kept for compatibility: external code used to synchronize on this mutex.
    def mutex
      @mutex ||= Mutex.new
    end

    private

    def clear
      with_lock { File.write(file_path, '') }
    end

    def read_state
      state = State.new
      contents = locked_read
      return state if contents.empty?

      if legacy_pid_list?(contents)
        JSON.parse(contents).each_with_index do |pid, index|
          state.apply!('op' => 'add', 'pid' => pid, 'token' => "legacy-#{index}-#{pid}", 'seq' => index + 1)
        end
        state.legacy = true
        return state
      end

      contents.each_line do |line|
        line = line.strip
        next if line.empty?

        record = parse_record(line)
        state.apply!(record) if record
      end
      state
    end

    def append_record(record, state)
      if state.legacy || torn_log?
        rewrite_with(record, state)
      else
        File.open(file_path, 'a') { |file| file.puts(record.to_json) }
      end
    end

    def torn_log?
      return false unless File.exist?(file_path) && !File.empty?(file_path)

      File.read(file_path).each_line.any? do |line|
        stripped = line.strip
        !stripped.empty? && parse_record(stripped).nil?
      end
    end

    def resolve_registration(state, pid, token)
      if token
        return state.registrations.reverse.detect do |registration|
          registration.token == token && registration.pid == pid
        end
      end

      owned = state.registrations.reverse.detect do |registration|
        registration.pid == pid && @owned_tokens.key?(registration.token)
      end
      return owned if owned

      # Backward-compatible fallback for callers using the old token-less API:
      # a writer that never registered this pid revokes its current generation.
      unless @known_pids.key?(pid)
        return state.registrations.reverse.detect { |registration| registration.pid == pid }
      end

      nil
    end

    def legacy_pid_list?(contents)
      parsed = JSON.parse(contents)
      parsed.is_a?(Array) && parsed.all? { |pid| pid.is_a?(Integer) }
    rescue JSON::ParserError
      false
    end

    def parse_record(line)
      record = JSON.parse(line)
      return unless record.is_a?(Hash)
      return unless %w[add delete].include?(record['op'])
      return unless record['pid'].is_a?(Integer) && record['token'].is_a?(String)
      return if record['op'] == 'delete' && !record['ref'].is_a?(String)

      record
    rescue JSON::ParserError
      nil
    end

    def rewrite_with(record, state)
      lines = state.registrations.map do |registration|
        {
          'seq' => registration.seq,
          'op' => 'add',
          'pid' => registration.pid,
          'token' => registration.token
        }.to_json
      end
      lines << record.to_json
      atomic_write("#{lines.join("\n")}\n")
    end

    def atomic_write(contents)
      directory = File.dirname(file_path)
      Tempfile.create(File.basename(file_path), directory) do |tempfile|
        tempfile.write(contents)
        tempfile.flush
        tempfile.close
        begin
          File.rename(tempfile.path, file_path)
        rescue Errno::EACCES, Errno::EEXIST
          # Windows does not allow renaming over an existing file.
          File.write(file_path, contents)
          File.delete(tempfile.path) if File.exist?(tempfile.path)
        end
      end
    end

    def with_lock
      FileUtils.mkdir_p(File.dirname(file_path))
      File.open(lock_path, File::RDWR | File::CREAT, 0o644) do |lock_file|
        lock_file.flock(File::LOCK_EX)
        yield
      end
    end

    def locked_read
      return '' unless File.exist?(file_path)

      File.read(file_path)
    end

    def lock_path
      "#{file_path}.lock"
    end

    class State
      attr_accessor :legacy
      attr_reader :registrations, :max_seq

      def initialize
        @registrations = []
        @tokens = {}
        @max_seq = 0
        @legacy = false
      end

      def apply!(record)
        seq = record['seq']
        @max_seq = seq if seq.is_a?(Integer) && seq > @max_seq

        case record['op']
        when 'add'
          registration = Registration.new(
            token: record['token'],
            pid: record['pid'],
            seq: seq || next_seq
          )
          @registrations << registration
          @tokens[registration.token] = registration
        when 'delete'
          registration = @tokens.delete(record['ref'])
          @registrations.delete(registration) if registration
        end
      end

      def next_seq
        max_seq + 1
      end
    end
  end
end
