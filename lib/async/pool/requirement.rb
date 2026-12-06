# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

module Async
	module Pool
		class Controller
			# A capability requirement declared by a caller at acquisition time.
			#
			# The requirement is captured once when {Controller#acquire} is entered and
			# is held for the whole wait/lease. It deliberately does not read any
			# mutable state from the resource or pool, so a resource's tags or
			# capabilities changing while a lease is in flight cannot change what the
			# holder is entitled to.
			class Requirement
				# Build a requirement from a keyword-style declaration.
				#
				# @parameter multiplex [Boolean] whether a resource capable of parallel streams is required.
				# @returns [Requirement | Nil] `nil` when no capability is declared, preserving the legacy entry point.
				def self.build(multiplex: nil)
					return nil if multiplex.nil?

					unless multiplex.equal?(true) || multiplex.equal?(false)
						raise ArgumentError,
							"multiplex must be a boolean (true or false), got #{multiplex.inspect}!"
					end

					return new(multiplex)
				end

				# @parameter multiplex [Boolean] the declared capability.
				def initialize(multiplex)
					@multiplex = multiplex
				end

				# @attribute [Boolean] whether parallel-stream capability is required.
				attr :multiplex

				# Whether the requirement demands a multiplex resource.
				def multiplex?
					@multiplex == true
				end

				def == other
					other.is_a?(self.class) && other.multiplex? == self.multiplex?
				end

				alias eql? ==

				def hash
					[self.class, @multiplex].hash
				end

				def to_s
					if multiplex?
						"multiplex"
					else
						"singleplex"
					end
				end
			end
		end
	end
end
