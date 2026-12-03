require "spec_helper"

module Capistrano
  class Configuration
    describe HostFilter do
      subject(:host_filter) { HostFilter.new(values) }

      let(:available) do
        [Server.new("server1"),
         Server.new("server2"),
         Server.new("server3"),
         Server.new("server4"),
         Server.new("server10")]
      end

      shared_examples "it filters hosts correctly" do |expected|
        it "filters correctly" do
          set = host_filter.filter(available)
          expect(set.map(&:hostname)).to eq(expected)
        end
      end

      describe "#filter" do
        context "with a string" do
          let(:values) { "server1" }
          it_behaves_like "it filters hosts correctly", %w{server1}

          context "and a single server" do
            let(:available) { Server.new("server1") }
            it_behaves_like "it filters hosts correctly", %w{server1}
          end
        end

        context "with a comma separated string" do
          let(:values) { "server1,server10" }
          it_behaves_like "it filters hosts correctly", %w{server1 server10}
        end

        context "with an array of strings" do
          let(:values) { %w{server1 server3} }
          it_behaves_like "it filters hosts correctly", %w{server1 server3}
        end

        context "with mixed splittable and unsplittable strings" do
          let(:values) { %w{server1 server2,server3} }
          it_behaves_like "it filters hosts correctly", %w{server1 server2 server3}
        end

        context "with a regexp" do
          let(:values) { "server[13]$" }
          it_behaves_like "it filters hosts correctly", %w{server1 server3}
        end

        context "with a regexp with line boundaries" do
          let(:values) { "^server" }
          it_behaves_like "it filters hosts correctly", %w{server1 server2 server3 server4 server10}
        end

        context "with a regexp with a comma" do
          let(:values) { 'server\d{1,3}$' }
          it_behaves_like "it filters hosts correctly", %w{server1 server2 server3 server4 server10}
        end

        context "without number" do
          let(:values) { "server" }
          it_behaves_like "it filters hosts correctly", %w{}
        end

        context "with identity-qualified endpoint strings" do
          let(:available) do
            [Server.new("alice@fixture:2222"),
             Server.new("bob@fixture:2222"),
             Server.new("alice@fixture:2223"),
             Server.new("db1")]
          end

          context "naming the endpoint with port only" do
            let(:values) { "fixture:2222" }
            it "matches every login identity bound to that endpoint" do
              expect(host_filter.filter(available).map(&:user).sort).to eq(%w(alice bob))
            end
          end

          context "naming user, host and port" do
            let(:values) { "alice@fixture:2222" }
            it "selects exactly that identity" do
              matches = host_filter.filter(available)
              expect(matches.map(&:user)).to eq(%w(alice))
              expect(matches.map(&:port)).to eq([2222])
            end
          end

          context "using a comma separated identity list" do
            let(:values) { "alice@fixture:2222,bob@fixture:2222" }
            it "selects both named identities" do
              expect(host_filter.filter(available).map(&:user).sort).to eq(%w(alice bob))
            end
          end

          context "matching the legacy bare hostname" do
            let(:values) { "db1" }
            it_behaves_like "it filters hosts correctly", %w{db1}
          end
        end
      end
    end
  end
end
