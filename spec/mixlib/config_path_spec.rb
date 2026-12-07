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

require File.expand_path(File.join(File.dirname(__FILE__), "..", "spec_helper"))

describe Mixlib::Config::ConfigPath do
  describe ".parse" do
    it "splits an unquoted dotted string into nested segments" do
      path = described_class.parse("health.delay")
      expect(path.segments).to eq([:health, :delay])
      expect(path.segment_objects.map(&:literal?)).to eq([false, false])
    end

    it "keeps a quoted segment literal, including its dots" do
      path = described_class.parse('"health.delay"')
      expect(path.segments).to eq([:"health.delay"])
      expect(path.literal?).to be(true)
    end

    it "supports single quotes for literal segments" do
      path = described_class.parse("'health.delay'")
      expect(path.segments).to eq([:"health.delay"])
      expect(path.literal?).to be(true)
    end

    it "mixes literal and nested segments" do
      path = described_class.parse('server."pool.size".count')
      expect(path.segments).to eq([:server, :"pool.size", :count])
      expect(path.segment_objects.map(&:literal?)).to eq([false, true, false])
    end

    it "rejects an unterminated quote" do
      expect { described_class.parse('"health.delay') }.to raise_error(ArgumentError)
    end

    it "rejects an empty path" do
      expect { described_class.parse("") }.to raise_error(ArgumentError)
    end
  end

  describe ".literal" do
    it "builds a single literal segment" do
      path = described_class.literal("health.delay")
      expect(path.segments).to eq([:"health.delay"])
      expect(path.to_s).to eq('"health.delay"')
    end
  end

  describe ".coerce" do
    it "passes an existing ConfigPath through unchanged" do
      path = described_class.path(:health, :delay)
      expect(described_class.coerce(path)).to be(path)
    end

    it "coerces an array of symbols into nested segments" do
      path = described_class.coerce([:health, :delay])
      expect(path.segments).to eq([:health, :delay])
    end

    it "coerces a symbol" do
      path = described_class.coerce(:delay)
      expect(path.segments).to eq([:delay])
    end

    it "rejects unrelated objects" do
      expect { described_class.coerce(42) }.to raise_error(ArgumentError)
    end
  end
end

describe "explicit config paths" do
  let(:config_class) do
    Class.new do
      extend Mixlib::Config

      default :"health.delay", "literal-default"
      config_context :health do
        default :delay, "nested-default"
      end
    end
  end

  let(:nested_path) { Mixlib::Config::ConfigPath.path(:health, :delay) }
  let(:literal_path) { Mixlib::Config::ConfigPath.literal("health.delay") }

  describe "read and write separation" do
    it "sends each update to its own real location" do
      config_class.write_path(nested_path, 30)
      config_class.write_path(literal_path, 99)

      expect(config_class.read_path(nested_path)).to eq(30)
      expect(config_class.read_path(literal_path)).to eq(99)
    end

    it "accepts a quoted string for the literal key" do
      config_class.write_path('"health.delay"', 99)
      expect(config_class.read_path('"health.delay"')).to eq(99)
      expect(config_class.health.delay).to eq("nested-default")
    end

    it "accepts an array of symbols for the nested path" do
      config_class.write_path([:health, :delay], 30)
      expect(config_class.read_path([:health, :delay])).to eq(30)
      expect(config_class[:"health.delay"]).to eq("literal-default")
    end

    it "works through the square bracket entry points" do
      config_class[nested_path] = 30
      config_class[literal_path] = 99

      expect(config_class[nested_path]).to eq(30)
      expect(config_class[literal_path]).to eq(99)
    end

    it "honors the configurable writes_value contract on the real owner" do
      klass = Class.new do
        extend Mixlib::Config

        configurable(:"health.delay") { |c| c.writes_value { |value| value * 2 } }
        config_context :health do
          configurable(:delay) { |c| c.writes_value { |value| value + 1 } }
        end
      end

      klass.write_path(literal_path, 10)
      klass.write_path(nested_path, 10)

      expect(klass[:"health.delay"]).to eq(20)
      expect(klass.health.delay).to eq(11)
    end
  end

  describe "ambiguity" do
    it "lists both candidates instead of choosing one when reading" do
      error = begin
        config_class.read_path("health.delay")
      rescue Mixlib::Config::AmbiguousConfigPathError => e
        e
      end

      expect(error).to be_a(Mixlib::Config::AmbiguousConfigPathError)
      expect(error.candidates.length).to eq(2)
      expect(error.candidates.map(&:names)).to include([:health, :delay], [:"health.delay"])
      expect(error.message).to include("health.delay")
    end

    it "lists both candidates instead of choosing one when writing" do
      expect do
        config_class.write_path("health.delay", 1)
      end.to raise_error(Mixlib::Config::AmbiguousConfigPathError) do |error|
        expect(error.candidates.length).to eq(2)
      end
    end

    it "does not raise for the same string once an explicit form is given" do
      expect { config_class.read_path(nested_path) }.to_not raise_error
      expect { config_class.read_path(literal_path) }.to_not raise_error
    end

    it "exposes candidates with their real scopes" do
      candidates = config_class.path_candidates("health.delay")
      descriptions = candidates.map(&:describe)

      expect(descriptions).to include(
        a_string_starting_with("health (config context in top-level scope)"),
        a_string_including('"health.delay" (literal key in top-level scope)')
      )
    end
  end

  describe "legacy direct access" do
    it "keeps dotted symbol hash access pointing at the literal key" do
      config_class[:"health.delay"] = "raw"
      expect(config_class[:"health.delay"]).to eq("raw")
      expect(config_class.health.delay).to eq("nested-default")
    end

    it "keeps method access pointing at the nested context" do
      config_class.health.delay = 5
      expect(config_class.health.delay).to eq(5)
      expect(config_class[:"health.delay"]).to eq("literal-default")
    end
  end

  describe "delete, save and restore" do
    before do
      config_class.write_path(nested_path, 30)
      config_class.write_path(literal_path, 99)
    end

    it "deletes only the selected literal key" do
      config_class.delete_path(literal_path)

      expect(config_class.read_path(literal_path)).to eq("literal-default")
      expect(config_class.read_path(nested_path)).to eq(30)
    end

    it "deletes only the selected nested key" do
      config_class.delete_path(nested_path)

      expect(config_class.read_path(nested_path)).to eq("nested-default")
      expect(config_class.read_path(literal_path)).to eq(99)
    end

    it "raises the ambiguity error when deleting a bare colliding string" do
      expect do
        config_class.delete_path("health.delay")
      end.to raise_error(Mixlib::Config::AmbiguousConfigPathError)
    end

    it "saves the two updates under distinguishable identifiers" do
      saved = config_class.save

      expect(saved[:"health.delay"]).to eq(99)
      expect(saved[:health]).to eq({ delay: 30 })
    end

    it "restores each identifier back to its own segment" do
      saved = config_class.save
      restored = Class.new do
        extend Mixlib::Config

        default :"health.delay", "literal-default"
        config_context :health do
          default :delay, "nested-default"
        end
      end

      restored.restore(saved)

      expect(restored.read_path(literal_path)).to eq(99)
      expect(restored.read_path(nested_path)).to eq(30)
    end
  end

  describe "non-colliding convenience usage" do
    let(:simple_class) do
      Class.new do
        extend Mixlib::Config

        default :alpha, "default"
      end
    end

    it "reads and writes a plain name with the string form" do
      expect(simple_class.read_path("alpha")).to eq("default")
      simple_class.write_path("alpha", "changed")
      expect(simple_class.read_path("alpha")).to eq("changed")
    end

    it "walks a declared nested path from a bare string" do
      klass = Class.new do
        extend Mixlib::Config

        config_context :server do
          default :port, 8080
        end
      end

      expect(klass.read_path("server.port")).to eq(8080)
      klass.write_path("server.port", 9090)
      expect(klass.read_path("server.port")).to eq(9090)
    end

    it "supports delete_path when no name collides" do
      klass = Class.new do
        extend Mixlib::Config

        default :plain, 7
      end

      klass.write_path("plain", 9)
      klass.delete_path("plain")
      expect(klass.read_path("plain")).to eq(7)
    end
  end

  describe "scope reporting" do
    let(:scoped_class) do
      Class.new do
        extend Mixlib::Config

        config_context :server do
          config_context :pool do
            default :size, 5
          end
        end
        default :"server.pool", "literal"
      end
    end

    it "labels every nested segment with the scope it lives in" do
      resolved = scoped_class.resolve_path("server.pool.size")

      expect(resolved.scopes).to eq([
        "top-level scope",
        "scope server",
        "scope server.pool",
      ])
      expect(resolved.segments.map(&:kind)).to eq([
        "config context",
        "config context",
        "configurable",
      ])
      expect(resolved.describe).to include("scope server.pool")
    end

    it "labels a quoted multi-level-looking path as a top-level literal key" do
      resolved = scoped_class.resolve_path('"server.pool"')

      expect(resolved.scopes).to eq(["top-level scope"])
      expect(resolved.segments.first.kind).to eq("literal key")
      expect(resolved.target).to eq("literal")
    end

    it "classifies context lists and hashes by their real kind" do
      klass = Class.new do
        extend Mixlib::Config

        config_context_list(:listeners, :listener) { default :port, 1 }
        config_context_hash(:backends, :backend) { default :weight, 1 }
      end

      list_path = klass.resolve_path("listeners")
      hash_path = klass.resolve_path("backends")

      expect(list_path.segments.first.kind).to eq("config context list")
      expect(hash_path.segments.first.kind).to eq("config context hash")
    end

    it "treats a single segment as unambiguous even when it contains a dot" do
      klass = Class.new do
        extend Mixlib::Config

        default :"health.delay", "only-literal"
      end

      expect(klass.read_path(:'health.delay')).to eq("only-literal")
    end
  end

  describe "strict mode" do
    let(:strict_class) do
      Class.new do
        extend Mixlib::Config
        config_strict_mode true

        default :known, 1
        config_context :health do
          default :delay, 10
        end
      end
    end

    it "does not silently bypass an unknown read" do
      expect do
        strict_class.read_path("unknown.field")
      end.to raise_error(Mixlib::Config::UnknownConfigOptionError, /Reading unsupported config value unknown/)
    end

    it "does not silently bypass an unknown write" do
      expect do
        strict_class.write_path("unknown.field", 2)
      end.to raise_error(Mixlib::Config::UnknownConfigOptionError, /Cannot set unsupported config value unknown/)
    end

    it "still allows an explicitly declared nested path" do
      strict_class.write_path([:health, :delay], 20)
      expect(strict_class.read_path([:health, :delay])).to eq(20)
    end
  end
end
