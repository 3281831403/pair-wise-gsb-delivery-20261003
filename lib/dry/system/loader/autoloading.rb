# frozen_string_literal: true

module Dry
  module System
    class Loader
      # Component loader for autoloading-enabled applications
      #
      # This behaves like the default loader, except instead of requiring the given path,
      # it loads the respective constant, allowing the autoloader to load the
      # corresponding file per its own configuration.
      #
      # Loaded constants are verified against the component's own file, just like the
      # default loader, so a constant supplied by a neighbouring component is never
      # mistaken for a successful load.
      #
      # @see Loader
      # @api public
      class Autoloading < Loader
        class << self
          def require!(component)
            trigger_autoload(component)
            self
          end

          private

          # Asks the autoloader to load the component's constant
          #
          # The lookup triggers the autoloader, and lets any failure raised while
          # loading the component's file propagate to the caller. The load status
          # is judged from where the constant actually came from.
          #
          # @api private
          def trigger_autoload(component)
            component.inflector.constantize(constant_name(component))
          end

          # Retries loading the component's file
          #
          # The autoloader is asked again first. Once it has consumed its autoload
          # for a file that failed to provide the expected constant, it will not
          # load that file again, so the file is then evaluated directly. Either
          # way, a file corrected after an earlier failed load is picked up, and a
          # foreign constant resolved by the autoloader is never taken as success.
          #
          # @api private
          def retry_load(component)
            begin
              trigger_autoload(component)
              constant, = probe(component)
              return if owned_by_component?(component, constant)
            rescue StandardError, ScriptError
              # Fall back to evaluating the file directly below.
            end

            Kernel.load(component.file_path.to_s)
          end
        end
      end
    end
  end
end
