#
# Copyright:: Copyright (c) 2009-2025 Progress Software Corporation and/or its subsidiaries or affiliates. All Rights Reserved.
# License:: Apache License, Version 2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

module Mixlib
  module Config
    # A ConfigPath identifies a real location inside a Mixlib::Config object.
    #
    # A path is an ordered list of segments.  A segment may be quoted, in which
    # case its name (including any dots in it) is treated literally; unquoted
    # segments walk into nested config contexts one level at a time.
    #
    # Examples:
    #
    #   ConfigPath.parse("health.delay")            # [health] -> [delay]
    #   ConfigPath.parse('"health.delay"')          # one literal segment
    #   ConfigPath.literal("health.delay")          # one literal segment
    #   ConfigPath.path(:health, :delay)            # two nested segments
    class ConfigPath
      Segment = Struct.new(:name, :quoted) do
        def literal?
          quoted
        end

        def to_s
          quoted ? "\"#{name}\"" : name.to_s
        end
      end

      # One entry per resolved segment, recording the scope it lives in.
      ResolvedSegment = Struct.new(:name, :quoted, :kind, :scope) do
        def literal?
          quoted
        end

        def describe
          rendered = quoted ? "\"#{name}\"" : name.to_s
          "#{rendered} (#{kind} in #{scope})"
        end
      end

      # The result of resolving a ConfigPath against a config class.
      class ResolvedPath
        attr_reader :path
        attr_reader :segments
        attr_reader :target
        attr_reader :target_context
        attr_reader :unresolved

        def initialize(path, segments, target, target_context, unresolved = nil)
          @path = path
          @segments = segments
          @target = target
          @target_context = target_context
          @unresolved = unresolved
        end

        def resolvable?
          unresolved.nil?
        end

        def names
          segments.map(&:name)
        end

        def scopes
          segments.map(&:scope)
        end

        def describe
          segments.map(&:describe).join(" -> ")
        end
      end

      class << self
        # Coerces a ConfigPath, Array of symbols, Symbol or dotted String into
        # a ConfigPath.  Strings are parsed for quoted segments.
        def coerce(path)
          case path
          when ConfigPath
            path
          when Array
            new(path.map { |segment| Segment.new(segment.to_sym, false) })
          when Symbol
            path.to_s.include?(".") ? literal(path.to_s) : new([Segment.new(path, false)])
          when String
            parse(path)
          else
            raise ArgumentError, "cannot convert #{path.class} into a ConfigPath"
          end
        end

        # Builds a path that walks nested config contexts.
        def path(*names)
          new(names.flatten.map { |name| Segment.new(name.to_sym, false) })
        end

        # Builds a single-segment path whose name is taken literally, dots and
        # all.  This selects real keys such as :"health.delay".
        def literal(name)
          new([Segment.new(name.to_sym, true)])
        end

        # Parses a dotted string.  Quoted segments ('"a.b"' or "'a.b'") are
        # kept literal; everything else is split on dots into nested segments.
        def parse(string)
          tokens = tokenize(string.to_s)
          raise ArgumentError, "config path cannot be empty" if tokens.empty?

          new(tokens)
        end

        private

        def tokenize(string)
          tokens = []
          remainder = string.strip
          until remainder.empty?
            if remainder.start_with?("\"", "'")
              quote = remainder[0]
              closing = remainder.index(quote, 1)
              raise ArgumentError, "unterminated quoted segment in config path #{string.inspect}" unless closing

              tokens << Segment.new(remainder[1...closing].to_sym, true)
              remainder = remainder[(closing + 1)..].strip
              remainder = remainder[1..].strip if remainder.start_with?(".")
            else
              dot = remainder.index(".")
              part = dot ? remainder[0...dot] : remainder
              raise ArgumentError, "empty segment in config path #{string.inspect}" if part.strip.empty?

              tokens << Segment.new(part.strip.to_sym, false)
              remainder = dot ? remainder[(dot + 1)..].strip : ""
            end
          end
          tokens
        end
      end

      attr_reader :segment_objects

      def initialize(segments)
        @segment_objects = segments
      end

      def segments
        segment_objects.map(&:name)
      end

      def quoted_segments
        segment_objects.select(&:literal?)
      end

      def literal?
        segment_objects.length == 1 && segment_objects.first.literal?
      end

      # A fully unquoted multi-segment path is the only form that can collide
      # with a literal dotted key and therefore needs ambiguity handling.
      def ambiguous_form?
        segment_objects.length > 1 && segment_objects.none?(&:literal?)
      end

      def to_s
        segment_objects.map do |segment|
          if segment.literal? || segment.name.to_s.include?(".")
            "\"#{segment.name}\""
          else
            segment.name.to_s
          end
        end.join(".")
      end

      def ==(other)
        other.is_a?(ConfigPath) && segments == other.segments
      end
      alias eql? ==

      def hash
        segments.hash
      end
    end
  end
end
