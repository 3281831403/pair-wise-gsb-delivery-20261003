require "spec_helper"

module Capistrano
  class DummyRollbackDSL
    include DSL
  end

  describe DSL::Rollback do
    let(:dsl) { DummyRollbackDSL.new }

    let(:n) { "20240101000003" }
    let(:m) { "20240101000002" }
    let(:k) { "20240101000001" }
    let(:l) { "20240101000000" }

    let(:h1) { stub(to_s: "h1") }
    let(:h2) { stub(to_s: "h2") }

    before do
      dsl.set(:deploy_to, "/var/www/app")
    end

    describe "#collect_release_manifests" do
      it "collects releases and the current symlink target per host" do
        dsl.stubs(:release_roles).with(:all).returns([h1, h2])
        dsl.stubs(:on).multiple_yields([h1], [h2])
        dsl.stubs(:releases_path).returns(Pathname.new("/var/www/app/releases"))
        dsl.stubs(:current_path).returns(Pathname.new("/var/www/app/current"))
        dsl.stubs(:test).returns(true)
        dsl.stubs(:capture).with(:ls, "-xt", Pathname.new("/var/www/app/releases"))
           .returns("#{n} #{m} #{l}", "#{n} #{k} #{l}")
        dsl.stubs(:capture).with(:readlink, Pathname.new("/var/www/app/current"))
           .returns("/var/www/app/releases/#{n}")

        manifests = dsl.collect_release_manifests

        expect(manifests).to eq(
          "h1" => { releases: [n, m, l], current: n },
          "h2" => { releases: [n, k, l], current: n }
        )
      end

      it "records a missing current symlink as nil" do
        dsl.stubs(:release_roles).with(:all).returns([h1])
        dsl.stubs(:on).multiple_yields(h1)
        dsl.stubs(:releases_path).returns(Pathname.new("/var/www/app/releases"))
        dsl.stubs(:current_path).returns(Pathname.new("/var/www/app/current"))
        dsl.stubs(:test).returns(false)
        dsl.stubs(:capture).with(:ls, "-xt", Pathname.new("/var/www/app/releases"))
           .returns("#{n} #{l}")

        manifests = dsl.collect_release_manifests

        expect(manifests).to eq("h1" => { releases: [n, l], current: nil })
      end
    end

    describe "#resolve_rollback_plan" do
      let(:manifests) do
        {
          "h1" => { releases: [n, m, l], current: n },
          "h2" => { releases: [n, k, l], current: n }
        }
      end

      it "writes the shared plan once for every host" do
        dsl.stubs(:releases_path).returns(Pathname.new("/var/www/app/releases"))

        plan = dsl.resolve_rollback_plan(manifests)

        expect(plan.target).to eq(l)
        expect(dsl.fetch(:rollback_timestamp)).to eq(l)
        expect(dsl.fetch(:release_timestamp)).to eq(l)
        expect(dsl.fetch(:release_path)).to eq(Pathname.new("/var/www/app/releases/#{l}"))
      end

      it "keeps the shared settings untouched when no common release exists" do
        dsl.set(:release_path, "original")
        dsl.set(:rollback_timestamp, "original")
        incompatible = {
          "h1" => { releases: [n, m], current: n },
          "h2" => { releases: [n, k], current: n }
        }

        expect do
          dsl.resolve_rollback_plan(incompatible)
        end.to raise_error(RollbackPlan::NoPlanError) do |error|
          expect(error.reason).to eq(:no_common_release)
        end

        expect(dsl.fetch(:release_path)).to eq("original")
        expect(dsl.fetch(:rollback_timestamp)).to eq("original")
      end

      it "verifies an explicit release on every host before switching" do
        expect do
          dsl.resolve_rollback_plan(manifests, m)
        end.to raise_error(RollbackPlan::NoPlanError) do |error|
          expect(error.reason).to eq(:release_unavailable)
          expect(error.details[:release]).to eq(m)
          expect(error.details[:missing_on]).to eq("h2" => [m])
        end
      end

      it "accepts an explicit release present on every host" do
        dsl.stubs(:releases_path).returns(Pathname.new("/var/www/app/releases"))

        plan = dsl.resolve_rollback_plan(manifests, l)

        expect(plan.target).to eq(l)
        expect(dsl.fetch(:rollback_timestamp)).to eq(l)
      end
    end

    describe "#rollback_plan_error_messages" do
      it "lists the release each host is missing for explicit requests" do
        error = RollbackPlan::NoPlanError.new(
          :release_unavailable,
          release: m,
          missing_on: { "h2" => [m] }
        )

        messages = dsl.rollback_plan_error_messages(error)

        expect(messages.first).to include(m)
        expect(messages.last).to include("h2").and include(m)
      end

      it "explains the absence of a common release with per-host gaps" do
        error = RollbackPlan::NoPlanError.new(
          :no_common_release,
          "h1" => [k],
          "h2" => [m]
        )

        messages = dsl.rollback_plan_error_messages(error)

        expect(messages.first).to include("no release")
        expect(messages).to include(include("h1").and include(k))
        expect(messages).to include(include("h2").and include(m))
      end

      it "falls back to the generic message when no older release exists" do
        error = RollbackPlan::NoPlanError.new(:no_candidate, "h1" => [n])

        expect(dsl.rollback_plan_error_messages(error))
          .to eq([I18n.t(:cannot_rollback, scope: :capistrano)])
      end
    end
  end
end
