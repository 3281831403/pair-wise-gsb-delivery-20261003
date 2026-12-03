require "spec_helper"

module Capistrano
  describe RollbackPlan do
    # Release timestamps used across the examples: N is newest, L is the
    # release kept on every host, M and K exist on one host only.
    let(:n) { "20240101000003" }
    let(:m) { "20240101000002" }
    let(:k) { "20240101000001" }
    let(:l) { "20240101000000" }

    let(:h1) do
      { releases: [n, m, l], current: n }
    end
    let(:h2) do
      { releases: [n, k, l], current: n }
    end

    describe "#resolve" do
      context "without an explicit release" do
        it "picks the newest release every host can roll back to" do
          plan = described_class.new("h1" => h1, "h2" => h2).resolve

          expect(plan.target).to eq(l)
        end

        it "returns the same target regardless of host enumeration order" do
          forward = described_class.new("h1" => h1, "h2" => h2).resolve
          reversed = described_class.new("h2" => h2, "h1" => h1).resolve

          expect(reversed.target).to eq(forward.target)
          expect(reversed.target).to eq(l)
        end

        it "ignores the order releases happen to be listed in" do
          shuffled_h1 = { releases: h1[:releases].shuffle, current: n }
          shuffled_h2 = { releases: h2[:releases].shuffle, current: n }

          plan = described_class.new("h1" => shuffled_h1, "h2" => shuffled_h2).resolve

          expect(plan.target).to eq(l)
        end

        it "never treats a host-specific release as a shared target" do
          plan = described_class.new("h1" => h1, "h2" => h2).resolve

          expect(plan.target).to_not eq(m)
          expect(plan.target).to_not eq(k)
        end

        it "fails before choosing a target when a later host lacks the release" do
          incomplete = { releases: [n, k], current: n }

          expect do
            described_class.new("h1" => h1, "h2" => incomplete).resolve
          end.to raise_error(RollbackPlan::NoPlanError) do |error|
            expect(error.reason).to eq(:no_common_release)
            expect(error.details["h2"]).to include(l)
            expect(error.details["h1"]).to include(k)
          end
        end

        it "reports what each host is missing when no common release exists" do
          only_h1 = { releases: [n, m], current: n }
          only_h2 = { releases: [n, k], current: n }

          expect do
            described_class.new("h1" => only_h1, "h2" => only_h2).resolve
          end.to raise_error(RollbackPlan::NoPlanError) do |error|
            expect(error.details.keys).to match_array(%w[h1 h2])
            expect(error.details["h1"]).to eq([k])
            expect(error.details["h2"]).to eq([m])
          end
        end

        it "keeps the single-host behaviour of choosing the previous release" do
          plan = described_class.new("h1" => h1).resolve

          expect(plan.target).to eq(m)
        end

        it "does not roll forward to a release newer than the current one" do
          behind = { releases: [l, n], current: l }
          ahead = { releases: [l, m, n], current: n }

          plan = described_class.new("h1" => behind, "h2" => ahead).resolve

          expect(plan.target).to eq(l)
          expect(plan.hosts_already_current).to eq(["h1"])
        end

        it "fails when the only shared release is newer than a current release" do
          behind = { releases: [l], current: l }
          ahead = { releases: [l, n], current: n }

          expect do
            described_class.new("h1" => behind, "h2" => ahead).resolve
          end.to raise_error(RollbackPlan::NoPlanError) do |error|
            expect(error.reason).to eq(:no_candidate)
            expect(error.details.keys).to eq(["h1"])
          end
        end

        it "fails when a host has no older release to use" do
          single_release = { releases: [n], current: n }

          expect do
            described_class.new("h1" => single_release, "h2" => h2).resolve
          end.to raise_error(RollbackPlan::NoPlanError) do |error|
            expect(error.reason).to eq(:no_candidate)
            expect(error.details.keys).to include("h1")
          end
        end

        it "fails when no hosts are supplied" do
          expect do
            described_class.new({}).resolve
          end.to raise_error(RollbackPlan::NoPlanError) do |error|
            expect(error.reason).to eq(:no_hosts)
          end
        end
      end

      context "with an explicit release" do
        it "uses the requested release when every host has it" do
          plan = described_class.new("h1" => h1, "h2" => h2).resolve(l)

          expect(plan.target).to eq(l)
        end

        it "confirms the release host by host and fails when one lacks it" do
          incomplete = { releases: [n, k], current: n }

          expect do
            described_class.new("h1" => h1, "h2" => incomplete).resolve(l)
          end.to raise_error(RollbackPlan::NoPlanError) do |error|
            expect(error.reason).to eq(:release_unavailable)
            expect(error.details[:release]).to eq(l)
            expect(error.details[:missing_on].keys).to eq(["h2"])
          end
        end

        it "does not treat a host-specific release as available everywhere" do
          expect do
            described_class.new("h1" => h1, "h2" => h2).resolve(m)
          end.to raise_error(RollbackPlan::NoPlanError) do |error|
            expect(error.reason).to eq(:release_unavailable)
            expect(error.details[:missing_on].keys).to eq(["h2"])
          end
        end
      end

      context "current release tracking" do
        it "marks a host already pointing at the target instead of guessing" do
          already_on_l = { releases: [n, m, l], current: l }

          plan = described_class.new("h1" => already_on_l, "h2" => h2).resolve

          expect(plan.target).to eq(l)
          expect(plan.hosts_already_current).to eq(["h1"])
        end

        it "still selects the target from the symlink when the listing differs" do
          # N is not the last directory here; the decision must rely on the
          # reported current release rather than directory ordering.
          reordered = { releases: [l, m, n], current: n }

          plan = described_class.new("h1" => reordered, "h2" => h2).resolve

          expect(plan.target).to eq(l)
        end

        it "reports an explicit target already current as a plain state" do
          already_on_l = { releases: [n, l], current: l }

          plan = described_class.new("h1" => already_on_l).resolve(l)

          expect(plan.hosts_already_current).to eq(["h1"])
        end

        it "falls back to all but the newest release when current is unknown" do
          manifest = { releases: [l, n], current: nil }

          plan = described_class.new("h1" => manifest).resolve

          expect(plan.target).to eq(l)
          expect(plan.hosts_already_current).to be_empty
        end
      end
    end
  end
end
