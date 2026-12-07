#
# Author:: Progress Software Corporation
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

describe "atomic Mixlib::Config updates" do
  def build_config(evidence)
    Class.new do
      extend ::Mixlib::Config
      config_strict_mode true
      default :alpha, "original"

      config_context :network do
        config_context_list :addresses, :address do
          default :host, "original-host"
        end
      end

      config_attr_writer :first do |value|
        evidence << [value, alpha, network.addresses.map(&:host)]
        value.to_s.upcase
      end

      config_attr_writer :later do |value|
        network.addresses.each { |address| address.host = "hook-mutated" }
        network.address { host "hook-added" }
        evidence << [value, alpha, network.addresses.map(&:host), first]
        raise ArgumentError, "invalid later: #{value}" if value == :invalid
        value
      end
    end
  end

  let(:evidence) { [] }
  let(:klass) { build_config(evidence) }

  before do
    klass.network.address { host "original-host" }
  end

  it "rolls back earlier values and in-place changes to referenced nested objects" do
    old_network = klass.network
    old_addresses = klass.network.addresses
    old_address = old_addresses.first

    error = nil
    begin
      klass.from_hash(
        { alpha: "new-alpha", first: "first-value", later: :invalid },
        atomic: true
      )
    rescue ArgumentError => e
      error = e
    end

    expect(error.message).to include("later")
    expect(error.path).to eq("later")

    expect(klass.alpha).to eq("original")
    expect(klass.network).to equal(old_network)
    expect(klass.network.addresses).to equal(old_addresses)
    expect(old_addresses.map(&:host)).to eq(["original-host"])
    expect(old_addresses.first).to equal(old_address)
    expect(old_address.host).to eq("original-host")
  end

  it "restores nested objects shared with default values" do
    defaulted = Class.new do
      extend ::Mixlib::Config
      default :settings, { addresses: ["original"] }

      config_attr_writer :later do |value|
        settings[:addresses] << "hook-added"
        raise ArgumentError, "invalid later" if value == :invalid
        value
      end
    end

    old_addresses = defaulted.settings[:addresses]

    expect do
      defaulted.from_hash({ later: :invalid }, atomic: true)
    end.to raise_error(ArgumentError, /invalid later/)

    expect(old_addresses).to eq(["original"])
    expect(defaulted.settings[:addresses]).to eq(["original"])
  end

  it "runs write hooks in order against the values written so far" do
    begin
      klass.from_hash(
        { alpha: "new-alpha", first: "first-value", later: :invalid },
        atomic: true
      )
    rescue ArgumentError
      # The evidence is supposed to outlive the failed transaction.
    end

    expect(evidence.length).to eq(2)
    expect(evidence[0]).to eq(["first-value", "new-alpha", ["original-host"]])
    expect(evidence[1][0]).to eq(:invalid)
    expect(evidence[1][1]).to eq("new-alpha")
    expect(evidence[1][2]).to eq(["hook-mutated", "hook-added"])
    expect(evidence[1][3]).to eq("FIRST-VALUE")

    # Reading the restored values must not replay a write hook.
    klass.first
    klass.later
    klass.save
    expect(evidence.length).to eq(2)
  end

  it "keeps the original non-atomic behavior when no atomic option is used" do
    expect do
      klass.from_hash(alpha: "partial", later: :invalid)
    end.to raise_error(ArgumentError, /invalid later/)

    expect(klass.alpha).to eq("partial")
  end

  it "does not roll back a confirmed earlier batch when a later batch fails" do
    klass.apply_hash({ alpha: "kept", first: "kept-first" }, atomic: true)

    expect do
      klass.apply_hash({ alpha: "discarded", later: :invalid }, atomic: true)
    end.to raise_error(ArgumentError, /invalid later/)

    expect(klass.alpha).to eq("kept")
    expect(klass.first).to eq("KEPT-FIRST")

    klass.apply_hash({ alpha: "after", later: "valid" }, atomic: true)
    expect(klass.alpha).to eq("after")
    expect(klass.later).to eq("valid")
  end

  it "uses nested transaction savepoints" do
    klass.alpha = "outer-base"
    old_addresses = klass.network.addresses

    klass.transaction do
      klass.alpha = "outer"
      old_addresses.first.host = "outer-host"
      begin
        klass.transaction do
          klass.alpha = "inner"
          old_addresses.first.host = "inner-host"
          klass.network.address { host "inner-added" }
          raise "inner failure"
        end
      rescue RuntimeError
        # The outer transaction intentionally continues.
      end
      klass.network.address { host "outer-added" }
    end

    expect(klass.alpha).to eq("outer")
    expect(old_addresses.map(&:host)).to eq(["outer-host", "outer-added"])
  end

  it "preserves strict-mode validation errors and reports their path" do
    error = nil
    begin
      klass.from_hash({ alpha: "new-alpha", unknown_option: 1 }, atomic: true)
    rescue Mixlib::Config::UnknownConfigOptionError => e
      error = e
    end

    expect(error.message).to eq("Cannot set unsupported config value unknown_option.")
    expect(error.path).to eq("unknown_option")
    expect(klass.alpha).to eq("original")
  end

  it "can apply a Ruby config file atomically" do
    allow(IO).to receive(:read).with("atomic-config.rb").and_return(
      "alpha \"file-alpha\"\nlater :invalid\n"
    )

    expect do
      klass.from_file("atomic-config.rb", atomic: true)
    end.to raise_error(ArgumentError, /invalid later/)

    expect(klass.alpha).to eq("original")
  end
end
