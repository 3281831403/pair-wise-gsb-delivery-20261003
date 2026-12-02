require "spec_helper"

describe Dotenv::Diff do
  let(:before) { {} }
  let(:after) { {} }
  subject { Dotenv::Diff.new(a: before, b: after) }

  context "no changes" do
    let(:before) { {"A" => 1} }
    let(:after) { {"A" => 1} }

    it { expect(subject.added).to eq({}) }
    it { expect(subject.removed).to eq({}) }
    it { expect(subject.changed).to eq({}) }
    it { expect(subject.any?).to eq(false) }
    it { expect(subject.env).to eq({}) }
  end

  context "key added" do
    let(:after) { {"A" => 1} }

    it { expect(subject.added).to eq("A" => 1) }
    it { expect(subject.removed).to eq({}) }
    it { expect(subject.changed).to eq({}) }
    it { expect(subject.any?).to eq(true) }
    it { expect(subject.env).to eq("A" => 1) }
  end

  context "key removed" do
    let(:before) { {"A" => 1} }

    it { expect(subject.added).to eq({}) }
    it { expect(subject.removed).to eq("A" => 1) }
    it { expect(subject.changed).to eq({}) }
    it { expect(subject.any?).to eq(true) }
    it { expect(subject.env).to eq("A" => nil) }
  end

  context "key changed" do
    let(:before) { {"A" => 1} }
    let(:after) { {"A" => 2} }

    it { expect(subject.added).to eq({}) }
    it { expect(subject.removed).to eq({}) }
    it { expect(subject.changed).to eq("A" => [1, 2]) }
    it { expect(subject.any?).to eq(true) }
    it { expect(subject.env).to eq("A" => 2) }
  end

  describe "#seal" do
    let(:before) { {"tier" => "one"} }
    let(:after) { {"tier" => "two"} }

    it "returns a sealed report capturing the diff at sealing time" do
      report = subject.seal(step: "step-2")

      expect(report).to be_instance_of(Dotenv::Diff::Report)
      expect(report.step).to eq("step-2")
      expect(report.a).to eq("tier" => "one")
      expect(report.b).to eq("tier" => "two")
      expect(report.changed).to eq("tier" => ["one", "two"])
      expect(report.env).to eq("tier" => "two")
      expect(report).to be_any
    end

    it "keeps reporting the original values after the source hashes mutate" do
      report = subject.seal

      before["tier"].replace("next")

      expect(report.changed).to eq("tier" => ["one", "two"])
      expect(report.a).to eq("tier" => "one")
      expect(report.b).to eq("tier" => "two")
      # repeated reads stay stable
      expect(report.changed).to eq("tier" => ["one", "two"])
    end

    it "retains the original, still-live objects alongside the sealed copy" do
      report = subject.seal

      expect(report.live_a).to equal(before)
      expect(report.live_b).to equal(after)

      before["tier"].replace("next")

      expect(report.live_a["tier"]).to eq("next")
      # a fresh, live diff observes the real new value
      expect(Dotenv::Diff.new(a: before, b: after).changed).to eq("tier" => ["next", "two"])
    end

    it "prevents rewriting archived values through strings read from the report" do
      report = subject.seal

      expect { report.changed.fetch("tier").first.replace("hacked") }.to raise_error(FrozenError)
      expect { report.a.fetch("tier").replace("hacked") }.to raise_error(FrozenError)
      expect(report.changed).to eq("tier" => ["one", "two"])
    end

    it "deep freezes nested values in the sealed copy" do
      nested = Dotenv::Diff.new(
        a: {"x" => {"k" => ["one"]}},
        b: {"x" => {"k" => ["two"]}}
      ).seal

      expect { nested.b.fetch("x").fetch("k").first.replace("z") }.to raise_error(FrozenError)
    end

    it "cannot be altered by mutating a hash returned from an accessor" do
      report = subject.seal

      report.a["tier"] = "hacked"

      expect(report.a).to eq("tier" => "one")
    end
  end

  describe Dotenv::Diff::Report, ".chain" do
    let(:state_one) { {"v" => 1} }
    let(:state_two) { {"v" => 2} }
    let(:state_three) { {"v" => 3} }

    it "accepts reports whose intermediate states are the same object" do
      first = Dotenv::Diff.new(a: state_one, b: state_two).seal(step: "build")
      second = Dotenv::Diff.new(a: state_two, b: state_three).seal(step: "verify")

      expect(described_class.chain(first, second)).to eq([first, second])
      expect(described_class.chain([first, second])).to eq([first, second])
    end

    it "rejects equal but distinct intermediate objects and names the failing step" do
      first = Dotenv::Diff.new(a: state_one, b: state_two).seal(step: "build")
      disconnected = Dotenv::Diff.new(a: state_two.dup, b: state_three).seal(step: "verify")

      expect { described_class.chain(first, disconnected) }.to raise_error(
        Dotenv::Diff::Report::DisconnectedChain,
        /build.*verify/
      )
    end

    it "falls back to positional labels when a step has no name" do
      first = Dotenv::Diff.new(a: state_one, b: state_two).seal
      disconnected = Dotenv::Diff.new(a: state_two.dup, b: state_three).seal

      expect { described_class.chain(first, disconnected) }.to raise_error(
        Dotenv::Diff::Report::DisconnectedChain,
        /#1.*#2/
      )
    end
  end
end
