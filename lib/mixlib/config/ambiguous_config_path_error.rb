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
    # Raised when a dotted string can resolve to more than one real location
    # (for example a literal "health.delay" key and a health context's delay)
    # and the caller has not supplied an explicit path that disambiguates them.
    class AmbiguousConfigPathError < StandardError
      attr_reader :input
      attr_reader :candidates

      def initialize(input, candidates)
        @input = input
        @candidates = candidates
        super(build_message)
      end

      private

      def build_message
        descriptions = candidates.map { |candidate| "  - #{candidate.describe}" }
        "config path #{input.inspect} is ambiguous; it matches more than one location, use an explicit path:\n#{descriptions.join("\n")}"
      end
    end
  end
end
