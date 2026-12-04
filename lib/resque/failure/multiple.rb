module Resque
  module Failure
    # A Failure backend that uses multiple backends
    # delegates all queries to the first backend
    class Multiple < Base
      class BackendError < StandardError
        attr_reader :original_errors

        def initialize(original_errors = {})
          @original_errors = original_errors
          message = "Some backends raise error: " + @original_errors.map{|backend, e|
            "#{backend}:#{e.class}:#{e.message.inspect}"
          }.join("; ")
          super(message)
        end
      end

      class << self
        attr_accessor :classes
      end

      def self.configure
        yield self
        Resque::Failure.backend = self
      end

      def initialize(*args)
        super
        @backends = self.class.classes.map {|klass| klass.new(*args)}
      end

      def save
        errors = {}

        @backends.each do |backend|
          backend.failure_id = failure_id if backend.respond_to?(:failure_id=)
          backend.save
        rescue
          errors[backend.class] = $!
        end

        unless errors.empty?
          raise BackendError.new(errors)
        end
      end

      # The number of failures.
      def self.count(*args)
        classes.first.count(*args)
      end

      # Returns an array of all available failure queues
      def self.queues
        classes.first.queues
      end

      # Returns a paginated array of failure objects.
      def self.all(*args)
        classes.first.all(*args)
      end

      # Iterate across failed objects
      def self.each(*args, &block)
        classes.first.each(*args, &block)
      end

      # A URL where someone can go to view failures.
      def self.url
        classes.first.url
      end

      # Clear all failure objects
      def self.clear(*args)
        classes.first.clear(*args)
      end

      def self.requeue(*args)
        classes.first.requeue(*args)
      end

      def self.requeue_all
        classes.first.requeue_all
      end

      def self.requeue_queue(queue)
        classes.first.requeue_queue(queue)
      end

      # Backwards-compatible position based removal.
      #
      # Called with just an index this keeps the historical behaviour: the
      # same position is handed to every backend. That is only safe when every
      # backend stores the same record at the same position, which the
      # Multiple backend cannot guarantee - each backend receives its data at a
      # different time, so the same numeric index can point at different
      # records.
      #
      # Pass a `failure_id` to switch into identity based mode: the index is
      # then treated as a hint about where the record lives in the *first*
      # backend only, and every backend is asked to confirm the record at that
      # position (or found by scanning) really carries the id before removing
      # it. See ::remove_by_failure_id for the per-backend report.
      def self.remove(index, queue = nil, failure_id: nil)
        if failure_id.nil?
          classes.each { |klass| klass.remove(index, queue) }
          return
        end

        raise ArgumentError, "failure_id cannot be blank" if failure_id.to_s.strip.empty?

        remove_by_failure_id(failure_id, :index_hint => index, :queue => queue)
      end

      # Removes one failure, identified by its shared `failure_id`, from every
      # configured backend.
      #
      # A numeric index only has meaning inside the backend it was read from,
      # so each backend is handled independently: the record is located in that
      # backend, its identity is checked, and only then is the position based
      # `remove` of that same backend called. Nothing is ever removed on index
      # alone.
      #
      # Returns a report keyed by backend class:
      #
      #   {
      #     RedisBackend => {
      #       :status     => :removed | :missing | :ambiguous | :unverifiable,
      #       :failure_id => "the id that was asked for",
      #       :queue      => the queue passed in, if any,
      #       :index      => position that was removed, when one was,
      #       :reason     => human readable explanation,
      #       :error      => the exception, when a backend could not be checked
      #     }
      #   }
      #
      # Statuses:
      # * `:removed`      - the unique record with the id was confirmed and
      #                      removed.
      # * `:missing`      - the backend could be read but holds no record with
      #                      the id. It was never stored there or was already
      #                      removed; the two cases cannot be told apart.
      # * `:ambiguous`    - two different records carry the same id, so the
      #                      right one cannot be chosen. Nothing is removed.
      # * `:unverifiable` - the backend raised while being read or written, so
      #                      its storage could not be checked. It is left
      #                      untouched and can be retried independently later.
      #
      # `index_hint` is only used against the first backend, which is the one
      # the operator selected from. It is never reused as a common index.
      def self.remove_by_failure_id(failure_id, index_hint: nil, queue: nil)
        raise ArgumentError, "failure_id cannot be blank" if failure_id.to_s.strip.empty?

        report = {}
        classes.each_with_index do |klass, position|
          hint = position.zero? ? index_hint : nil
          report[klass] = remove_from_backend(klass, failure_id, hint, queue)
        end
        report
      end

      def self.remove_from_backend(klass, failure_id, index_hint, queue)
        base_report = { :failure_id => failure_id, :queue => queue }

        resolution = resolve_record(klass, failure_id, index_hint, queue)
        return base_report.merge(resolution) unless resolution[:status] == :found

        index = resolution[:index]

        begin
          klass.remove(index, queue)
        rescue StandardError => error
          return unverifiable_report(base_report, error,
                                     "the record was confirmed but could not be removed")
        end

        # The list can shift between the read that found the record and the
        # write that removes it, making the position based removal hit a
        # different record. Re-read the target record and confirm the removal
        # really removed the one that carried the id.
        current = begin
          klass.all(index, 1, queue)
        rescue StandardError
          # The removal itself succeeded; a backend that cannot be re-read is
          # reported as removed since that is the last known state.
          nil
        end

        if current.nil? || current['failure_id'] != failure_id
          base_report.merge(
            :status => :removed,
            :index  => index,
            :reason => "the record was confirmed by failure_id and removed"
          )
        else
          base_report.merge(
            :status => :unverifiable,
            :index  => index,
            :reason => "the record moved between reading and removing; the " \
                       "record carrying this failure_id is still present"
          )
        end
      end
      private_class_method :remove_from_backend

      # Locates the record carrying the id inside one backend. The first
      # backend may be given an index hint (the position the operator selected
      # from); it is only accepted when the record at that position really
      # carries the id, otherwise the whole backend is scanned.
      def self.resolve_record(klass, failure_id, index_hint, queue)
        if index_hint
          hinted = begin
            klass.all(index_hint, 1, queue)
          rescue StandardError => error
            return unverifiable_resolution(error, "could not read the hinted record")
          end

          return { :status => :found, :index => index_hint, :item => hinted } if
            hinted && hinted['failure_id'] == failure_id
        end

        matches = scan_for_failure_id(klass, failure_id, queue)

        case matches.length
        when 0
          {
            :status => :missing,
            :reason => "no record with this failure_id is present; it may " \
                       "never have been stored here or may already be removed"
          }
        when 1
          {
            :status => :found,
            :index  => matches.first[0],
            :item   => matches.first[1]
          }
        else
          {
            :status => :ambiguous,
            :index  => matches.map(&:first),
            :reason => "two different records reference the same " \
                       "failure_id; refusing to guess which one to remove"
          }
        end
      rescue ScanError => error
        unverifiable_resolution(error.original_error,
                                "the backend could not be scanned")
      end
      private_class_method :resolve_record

      # Collects every [index, item] pair carrying the id so duplicate ids can
      # be detected instead of silently removing one of the wrong records.
      def self.scan_for_failure_id(klass, failure_id, queue)
        matches = []
        klass.each(0, klass.count(queue), queue) do |index, item|
          matches << [index, item] if item && item['failure_id'] == failure_id
        end
        matches
      rescue StandardError => error
        raise ScanError.new(error)
      end
      private_class_method :scan_for_failure_id

      def self.unverifiable_report(base_report, error, reason)
        base_report.merge(
          :status => :unverifiable,
          :reason => "#{reason} (#{error.class}: #{error.message})",
          :error  => error
        )
      end
      private_class_method :unverifiable_report

      def self.unverifiable_resolution(error, reason)
        {
          :status => :unverifiable,
          :reason => "#{reason} (#{error.class}: #{error.message})",
          :error  => error
        }
      end
      private_class_method :unverifiable_resolution

      # Raised internally so a failure while scanning can be distinguished from
      # the nil pair that means "no match".
      class ScanError < StandardError
        attr_reader :original_error

        def initialize(original_error)
          @original_error = original_error
          super("#{original_error.class}: #{original_error.message}")
        end
      end
    end
  end
end
