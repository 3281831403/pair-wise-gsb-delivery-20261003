require "spec_helper"

describe "deploy:rollback_release_path" do
  let(:main) { TOPLEVEL_BINDING.eval("self") }
  let(:n) { "20240101000003" }
  let(:m) { "20240101000002" }
  let(:k) { "20240101000001" }
  let(:l) { "20240101000000" }

  before do
    Rake::Task.clear
    load File.expand_path("../../../../../lib/capistrano/tasks/deploy.rake", __FILE__)
    Capistrano::Configuration.reset!
    main.set(:deploy_to, "/var/www/app")
  end

  after do
    Rake::Task.clear
    ENV.delete("ROLLBACK_RELEASE")
  end

  def invoke
    Rake::Task["deploy:rollback_release_path"].invoke
  end

  it "resolves one release shared by every host and writes it once" do
    manifests = {
      "h1" => { releases: [n, m, l], current: n },
      "h2" => { releases: [n, k, l], current: n }
    }
    main.stubs(:collect_release_manifests).returns(manifests)
    main.stubs(:on).multiple_yields([stub(to_s: "h1")], [stub(to_s: "h2")])

    invoke

    expect(main.fetch(:rollback_timestamp)).to eq(l)
    expect(main.fetch(:release_timestamp)).to eq(l)
  end

  it "does not change the shared target when no common release exists" do
    main.set(:release_path, "untouched")
    main.set(:rollback_timestamp, "untouched")
    incompatible = {
      "h1" => { releases: [n, m], current: n },
      "h2" => { releases: [n, k], current: n }
    }
    main.stubs(:collect_release_manifests).returns(incompatible)
    main.stubs(:on).multiple_yields([stub(to_s: "h1")])
    main.stubs(:error)

    expect { invoke }.to raise_error(SystemExit)

    expect(main.fetch(:release_path)).to eq("untouched")
    expect(main.fetch(:rollback_timestamp)).to eq("untouched")
  end

  it "rejects an explicit release missing on any host without switching" do
    ENV["ROLLBACK_RELEASE"] = m
    main.set(:rollback_timestamp, "untouched")
    manifests = {
      "h1" => { releases: [n, m, l], current: n },
      "h2" => { releases: [n, k, l], current: n }
    }
    main.stubs(:collect_release_manifests).returns(manifests)
    main.stubs(:on).multiple_yields([stub(to_s: "h2")])
    main.stubs(:error)

    expect { invoke }.to raise_error(SystemExit)

    expect(main.fetch(:rollback_timestamp)).to eq("untouched")
  end

  it "announces hosts already pointing at the planned release" do
    manifests = {
      "h1" => { releases: [n, m, l], current: l },
      "h2" => { releases: [n, k, l], current: n }
    }
    main.stubs(:collect_release_manifests).returns(manifests)
    main.stubs(:on).multiple_yields([stub(to_s: "h1")], [stub(to_s: "h2")])
    main.stubs(:info)
    main.expects(:info).with(includes("h1")).at_least_once

    invoke

    expect(main.fetch(:rollback_timestamp)).to eq(l)
  end
end
