require "spec_helper"

module Capistrano
  class Configuration
    describe "target identity on a shared endpoint" do
      let(:servers) { Servers.new }

      def users_for(role)
        servers.roles_for([role]).map(&:user)
      end

      describe "the cap-04 fixture order" do
        before do
          servers.add_host("alice@fixture:2222", roles: [:writer], deploy_to: "/srv/alice")
          servers.add_host("bob@fixture:2222", roles: [:reader], deploy_to: "/srv/bob")
          servers.add_host("alice@fixture:2222", roles: [:audit], deploy_to: "/srv/alice")
        end

        it "keeps one target per login identity" do
          expect(servers.count).to eq(2)
        end

        it "resolves writer and audit to the same alice target" do
          writer = servers.roles_for([:writer]).first
          audit = servers.roles_for([:audit]).first
          expect(writer).to be(audit)
          expect(writer.user).to eq("alice")
          expect(writer.roles).to eq(Set.new(%i(writer audit)))
        end

        it "resolves reader to the bob target" do
          reader = servers.roles_for([:reader]).first
          expect(reader.user).to eq("bob")
          expect(reader.roles).to eq(Set.new([:reader]))
        end

        it "does not leak one identity remote configuration into another role" do
          alice = servers.roles_for([:writer]).first
          bob = servers.roles_for([:reader]).first

          expect(alice.fetch(:deploy_to)).to eq("/srv/alice")
          expect(bob.fetch(:deploy_to)).to eq("/srv/bob")
          expect(alice.matches?(bob)).to be(false)
          expect(alice.matches?(servers.roles_for([:audit]).first)).to be(true)
        end

        it "selects both identities when only the endpoint is given" do
          matches = HostFilter.new("fixture:2222").filter(servers.to_a)
          expect(matches.map(&:user).sort).to eq(%w(alice bob))
        end

        it "selects a single identity when the host string names the user" do
          alice_matches = HostFilter.new("alice@fixture:2222").filter(servers.to_a)
          bob_matches = HostFilter.new("bob@fixture:2222").filter(servers.to_a)

          expect(alice_matches.map(&:user)).to eq(%w(alice))
          expect(bob_matches.map(&:user)).to eq(%w(bob))
        end

        it "still filters by bare hostname using the legacy range" do
          expect(HostFilter.new("fixture").filter(servers.to_a).map(&:user).sort)
            .to eq(%w(alice bob))
        end
      end

      describe "declaration order is reversed" do
        before do
          servers.add_host("bob@fixture:2222", roles: [:reader], deploy_to: "/srv/bob")
          servers.add_host("alice@fixture:2222", roles: [:writer], deploy_to: "/srv/alice")
          servers.add_host("alice@fixture:2222", roles: [:audit], deploy_to: "/srv/alice")
        end

        it "groups roles by identity regardless of registration order" do
          expect(servers.count).to eq(2)
          expect(users_for(:writer)).to eq(%w(alice))
          expect(users_for(:audit)).to eq(%w(alice))
          expect(users_for(:reader)).to eq(%w(bob))
          expect(servers.roles_for([:writer]).first)
            .to be(servers.roles_for([:audit]).first)
        end
      end

      describe "only one login user is present" do
        before do
          servers.add_host("alice@fixture:2222", roles: [:writer], deploy_to: "/srv/alice")
          servers.add_host("alice@fixture:2222", roles: [:audit], deploy_to: "/srv/alice")
        end

        it "merges the repeated identity into a single target with merged roles" do
          expect(servers.count).to eq(1)
          target = servers.roles_for([:all]).first
          expect(target.user).to eq("alice")
          expect(target.roles).to eq(Set.new(%i(writer audit)))
        end
      end

      describe "ordinary nodes on different ports" do
        it "keeps user-qualified nodes on distinct ports separate" do
          servers.add_host("alice@fixture:2222", roles: [:writer])
          servers.add_host("alice@fixture:2223", roles: [:writer])
          expect(servers.count).to eq(2)
          expect(servers.roles_for([:writer]).map(&:port).sort).to eq([2222, 2223])
        end

        it "keeps bare endpoint nodes on distinct ports separate" do
          servers.add_host("fixture:2222", roles: [:web])
          servers.add_host("fixture:2223", roles: [:web])
          expect(servers.count).to eq(2)
          expect(HostFilter.new("fixture:2222").filter(servers.to_a).map(&:port)).to eq([2222])
        end
      end

      describe "legacy one-endpoint-one-target behaviour" do
        it "keeps distinct :user configurations on one endpoint as separate targets" do
          servers.add_role(:app, %w{1}, user: "nick")
          servers.add_role(:app, %w{1}, user: "fred")
          expect(servers.count).to eq(2)
          expect(servers.roles_for([:app]).map(&:user).sort).to eq(%w(fred nick))
        end

        it "merges repeated declarations of the same explicit identity" do
          servers.add_host("1", roles: [:app], user: "nick")
          servers.add_host("1", roles: [:web], user: "nick")
          expect(servers.count).to eq(1)
          expect(servers.roles_for([:app]).first.roles).to eq(Set.new(%i(app web)))
        end

        it "keeps a bare endpoint and a user-prefixed endpoint as distinct identities" do
          servers.add_host("1", roles: [:app], test: :value)
          servers.add_host("brian@1", roles: [:app], user: "nick")
          expect(servers.count).to eq(2)
          expect(servers.map(&:user).compact).to eq(%w(nick))
        end

        it "still merges repeated bare endpoints without any user" do
          servers.add_host("1", roles: [:app], test: :value)
          servers.add_host("1", roles: [:web], test: :other)
          expect(servers.count).to eq(1)
          expect(servers.roles_for([:all]).first.roles).to eq(Set.new(%i(app web)))
        end
      end

      describe "a user-less declaration when several identities exist" do
        before do
          servers.add_host("alice@fixture:2222", roles: [:writer])
          servers.add_host("bob@fixture:2222", roles: [:reader])
          servers.add_host("fixture:2222", roles: [:ops])
        end

        it "does not overwrite either identity-bound target" do
          expect(servers.count).to eq(3)
          expect(servers.map(&:user).compact.sort).to eq(%w(alice bob))
          expect(users_for(:writer)).to eq(%w(alice))
          expect(users_for(:reader)).to eq(%w(bob))
          expect(users_for(:ops)).to eq([nil])
        end

        it "still reports both identity configurations for an endpoint-only selector" do
          matches = HostFilter.new("fixture:2222").filter(servers.to_a)
          expect(matches.map(&:user).compact.sort).to eq(%w(alice bob))
        end
      end

      describe "selecting through the configuration filter entry point" do
        around do |example|
          old_hosts = ENV.delete("HOSTS")
          old_roles = ENV.delete("ROLES")
          example.run
        ensure
          ENV["HOSTS"] = old_hosts if old_hosts
          ENV["ROLES"] = old_roles if old_roles
        end

        it "honours an identity-qualified :filter host" do
          config = Configuration.new
          config.server("alice@fixture:2222", roles: [:writer])
          config.server("bob@fixture:2222", roles: [:reader])
          config.set(:filter, host: "alice@fixture:2222")

          filtered = config.filter(config.servers.to_a)
          expect(filtered.map(&:user)).to eq(%w(alice))
        end

        it "matches both targets for an endpoint-only :filter host" do
          config = Configuration.new
          config.server("alice@fixture:2222", roles: [:writer])
          config.server("bob@fixture:2222", roles: [:reader])
          config.set(:filter, host: "fixture:2222")

          filtered = config.filter(config.servers.to_a)
          expect(filtered.map(&:user).sort).to eq(%w(alice bob))
        end
      end
    end
  end
end
