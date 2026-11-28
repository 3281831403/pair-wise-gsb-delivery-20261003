# frozen_string_literal: true

require "dry/system/errors"

module Dry
  module System
    # Default component loader implementation
    #
    # This class is configured by default for every System::Container. You can
    # provide your own and use it in your containers too.
    #
    # @example
    #   class MyLoader < Dry::System::Loader
    #     def call(*args)
    #       constant.build(*args)
    #     end
    #   end
    #
    #   class MyApp < Dry::System::Container
    #     configure do |config|
    #       # ...
    #       config.component_dirs.loader = MyLoader
    #     end
    #   end
    #
    # ## Load path and status
    #
    # A component is loadable only when its constant is provided by the
    # component's own {Component#file_path}. A file that only establishes an
    # outer namespace does not count, even when a same-named constant exists in a
    # neighbouring component file, and such a constant is never reported as a
    # successful load of this component.
    #
    # - {.require!} triggers loading of the component's file
    # - {.load!} loads the component and returns its constant, verifying that the
    #   constant really belongs to the component
    # - {.source_location} / {.source_file} report where the constant was
    #   actually defined (its load origin)
    # - {.loaded_in?} reports whether that origin is the component's own file
    #
    # When a component's file is corrected after an earlier failed attempt, the
    # next load retries the file, so the corrected version is picked up. Files
    # that have not changed since their last attempt are not evaluated again.
    #
    # @api public
    class Loader
      # Tracks the file version seen on each component's last load attempt, so a
      # file is only re-evaluated once it has actually changed.
      #
      # @api private
      FILE_VERSIONS = {}
      private_constant :FILE_VERSIONS

      # @api private
      FILE_VERSIONS_MUTEX = Mutex.new
      private_constant :FILE_VERSIONS_MUTEX

      class << self
        # Triggers loading of the component's source file
        #
        # @api public
        def require!(component)
          load_source(component)
          self
        end

        # Loads the component and returns its constant
        #
        # Unlike {require!}, this verifies that the constant comes from the
        # component's own file. A same-named constant from another file is never
        # accepted, and the component's file is retried after it has been fixed.
        #
        # @raise [Dry::System::ComponentNotLoadableError] if the component could
        #   not be loaded from its own file
        #
        # @return [Class, Module] the component's constant
        #
        # @api public
        def load!(component)
          load_error = attempt_load(component)
          constant, probe_error = probe(component)

          if constant && owned_by_component?(component, constant)
            # The file established the component's own constant and then raised:
            # that failure belongs to the component's own code, so it is surfaced
            # unchanged rather than masked by the loader.
            raise load_error if load_error

            return constant
          end

          if load_error && !missing_constant_error?(load_error, component)
            # The file failed for a reason other than leaving the component's
            # constant undefined. When the file had already defined a constant
            # before failing, its NameError is re-raised as-is so its own "did you
            # mean?" hints survive; otherwise the failure is reported against this
            # component.
            raise load_error if constant && load_error.is_a?(NameError)

            return fail!(
              component,
              constant: constant,
              load_error: load_error,
              resolve_error: probe_error
            )
          end

          # The component's constant is missing, or a same-named constant from a
          # different file was found. Retry the component's file if it changed
          # since its last attempt, so a file corrected after an earlier failure
          # is picked up, then look again.
          if changed_since_last_attempt?(component)
            retry_error = attempt_retry(component)
            record_version(component)
            constant, retry_probe_error = probe(component)

            return constant if owned_by_component?(component, constant)

            return fail!(
              component,
              constant: constant,
              load_error: retry_error,
              resolve_error: retry_probe_error || probe_error
            )
          end

          record_version(component)

          fail!(
            component,
            constant: constant,
            load_error: load_error,
            resolve_error: probe_error
          )
        end

        # Returns an instance of the component
        #
        # Provided optional args are passed to object's constructor
        #
        # @param [Array] args Optional constructor args
        #
        # @return [Object]
        #
        # @api public
        def call(component, *args, **kwargs)
          constant = load!(component)

          if singleton?(constant)
            constant.instance(*args, **kwargs)
          else
            constant.new(*args, **kwargs)
          end
        end

        # Returns the component's class constant
        #
        # Raises {ComponentNotLoadableError} when the constant cannot be found or
        # is not provided by the component's own file.
        #
        # @return [Class]
        #
        # @api public
        def constant(component)
          constant, probe_error = probe(component)
          return constant if owned_by_component?(component, constant)

          # Retry by evaluating the file directly, so files corrected after an
          # earlier failure are picked up.
          retry_error = attempt_retry(component)
          record_version(component)
          constant, retry_probe_error = probe(component)

          return constant if owned_by_component?(component, constant)

          fail!(
            component,
            constant: constant,
            load_error: retry_error,
            resolve_error: retry_probe_error || probe_error
          )
        end

        # Returns where the component's constant was defined, as `[path, line]`
        #
        # This is the load origin actually used by Ruby, which may differ from
        # the component's own file when a same-named constant from elsewhere has
        # been resolved. Returns nil when the constant is not defined.
        #
        # @return [Array(String, Integer), nil]
        #
        # @api public
        def source_location(component)
          constant, = probe(component)
          constant && location_for(constant)
        end

        # Returns the file that defines the component's constant
        #
        # @return [String, nil]
        #
        # @api public
        def source_file(component)
          source_location(component)&.first
        end

        # Returns true if the component's constant comes from the component's own
        # source file
        #
        # @return [Boolean]
        #
        # @api public
        def loaded_in?(component)
          constant, = probe(component)
          owned_by_component?(component, constant)
        end

        private

        # Hook for subclasses: loads the component's file.
        #
        # @api private
        def load_source(component)
          require(component.require_path)
        end

        # Loads the component's file, returning any error raised while doing so
        #
        # @return [Exception, nil]
        #
        # @api private
        def attempt_load(component)
          require!(component)
          nil
        rescue StandardError, ScriptError => exception
          exception
        end

        # Retries loading the component's file, returning any error raised
        #
        # @return [Exception, nil]
        #
        # @api private
        def attempt_retry(component)
          return nil unless reloadable?(component)

          retry_load(component)
          nil
        rescue StandardError, ScriptError => exception
          exception
        end

        # Hook for subclasses: evaluates the component's file again
        #
        # @api private
        def retry_load(component)
          Kernel.load(component.file_path.to_s)
        end

        # @api private
        def reloadable?(component)
          file = component.file_path
          !file.nil? && ::File.file?(file.to_s)
        end

        # Returns a comparable signature of the component's current file contents
        #
        # @api private
        def file_version(component)
          file = component.file_path
          return nil unless reloadable?(component)

          stat = ::File.stat(file.to_s)
          [stat.mtime.to_f, stat.size]
        rescue SystemCallError
          nil
        end

        # Records the component's current file version and returns it
        #
        # @api private
        def record_version(component)
          version = file_version(component)
          FILE_VERSIONS_MUTEX.synchronize do
            FILE_VERSIONS[version_key(component)] = version
          end
          version
        end

        # Returns true when the component's file changed since the last attempt
        #
        # This guards the retry path: a file is only evaluated again after it has
        # actually been touched, so an unchanged file is not re-executed.
        #
        # @api private
        def changed_since_last_attempt?(component)
          previous = FILE_VERSIONS_MUTEX.synchronize { FILE_VERSIONS[version_key(component)] }
          current = file_version(component)

          return false if previous.nil? || current.nil?

          current != previous
        end

        # @api private
        def version_key(component)
          ::File.expand_path(component.file_path.to_s)
        rescue SystemCallError
          component.file_path.to_s
        end

        # Looks up the component's constant without raising
        #
        # @return [Array(Class, Module, nil), Array(nil, Exception)] the constant
        #   and, when the lookup failed, the error raised
        #
        # @api private
        def probe(component)
          [component.inflector.constantize(constant_name(component)), nil]
        rescue StandardError, ScriptError => exception
          [nil, exception]
        end

        # @api private
        def constant_name(component)
          component.inflector.camelize(component.const_path)
        end

        # Returns true when the error reports the component's own constant as
        # missing, rather than any other failure raised from within the file
        #
        # @api private
        def missing_constant_error?(error, component)
          return false unless error.is_a?(NameError)

          final_name = constant_name(component).split("::").last
          error.name.to_s == final_name
        end

        # Returns true when the constant is provided by the component's own file
        #
        # Constants defined outside the container's own root (e.g. by a gem that
        # the component's file requires) are accepted, since no other component of
        # this container provides them.
        #
        # @api private
        def owned_by_component?(component, constant)
          return false unless constant

          # Components built without a real source file (e.g. from an in-memory
          # constant) have nothing to compare against, so accept the constant.
          return true unless reloadable?(component)

          location = location_for(constant)
          return true unless location

          return true if same_file?(location.first, component.file_path.to_s)

          !within_container?(component, location.first)
        end

        # @api private
        def within_container?(component, path)
          root = component.root
          return false unless root

          root = ::File.expand_path(root.to_s)
          path = ::File.expand_path(path.to_s)

          path == root || path.start_with?("#{root}#{::File::SEPARATOR}")
        end

        # @api private
        def location_for(constant)
          return nil unless constant.respond_to?(:name)

          name = constant.name
          name && Object.const_source_location(name)
        rescue NameError
          nil
        end

        # @api private
        def same_file?(source, file)
          ::File.identical?(source.to_s, file.to_s)
        rescue SystemCallError
          ::File.expand_path(source.to_s) == ::File.expand_path(file.to_s)
        end

        # Raises {ComponentNotLoadableError} for the given component
        #
        # `resolve_error` is the failure from looking the constant up (used for
        # "Did you mean?" hints), while `load_error` is a failure raised while
        # evaluating the component's file (reported as its cause).
        #
        # @api private
        def fail!(component, constant: nil, load_error: nil, resolve_error: nil)
          defined_in = constant && location_for(constant)&.first
          defined_in = nil if defined_in && owned_by_component?(component, constant)

          source_path =
            if (load_error || defined_in) && reloadable?(component)
              component.file_path.to_s
            end

          error = ComponentNotLoadableError.new(
            component,
            resolve_error,
            constant_name: constant_name(component),
            source_path: source_path,
            load_error: load_error,
            defined_in: defined_in
          )

          load_error ? raise(error, cause: load_error) : raise(error)
        end

        # @api private
        def singleton?(constant)
          constant.respond_to?(:instance) && !constant.respond_to?(:new)
        end
      end
    end
  end
end
