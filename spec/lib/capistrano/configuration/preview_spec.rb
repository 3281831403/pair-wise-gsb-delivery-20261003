require "spec_helper"

# Minimal host that evaluates blocks against the given Variables instance, so
# a bare `fetch` inside a block behaves the same way it does in a deploy.
class TestHost
  def initialize(variables)
    @variables = variables
  end

  def set(key, value=nil, &block)
    if block
      @variables.set(key) { instance_exec(&block) }
    else
      @variables.set(key, value)
    end
  end

  def fetch(key, default=nil, &block)
    @variables.fetch(key, default, &block)
  end
end

module Capistrano
  class Configuration
    describe Preview do
      let(:variables) { Variables.new }
      let(:config) { Configuration.new }
      let(:host) { TestHost.new(variables) }

      def preview(overrides={})
        variables.preview(overrides)
      end

      def define_deployment
        host.set(:region) { fetch(:region_input) }
        host.set(:endpoint) { "https://#{fetch(:region)}.example.com" }
        variables
      end

      describe "#fetch with simulated inputs" do
        before do
          define_deployment
        end

        it "resolves lazy blocks using the simulated inputs" do
          view = preview(region_input: "stage-a")
          expect(view.fetch(:endpoint)).to eq("https://stage-a.example.com")
        end

        it "does not consume the input reserved for the real stage" do
          preview(region_input: "stage-a").fetch(:endpoint)
          expect(variables.keys).not_to include(:region_input)
        end

        it "keeps the stage-a value out of the underlying configuration" do
          preview(region_input: "stage-a").fetch(:endpoint)
          expect(variables.fetch_for(:endpoint, nil)).to respond_to(:call)
          expect(variables.fetch_for(:region, nil)).to respond_to(:call)
        end

        it "lets the real stage still be evaluated independently" do
          preview(region_input: "stage-a").fetch(:endpoint)
          variables.set(:region_input, "prod")
          expect(variables.fetch(:endpoint)).to eq("https://prod.example.com")
          expect(variables.fetch(:region)).to eq("prod")
        end

        it "keeps a preview read from marking the key as fetched" do
          preview(region_input: "stage-a").fetch(:endpoint)
          expect(variables.unused_keys).to include(:endpoint, :region)
        end
      end

      describe "caching within a view" do
        it "gives two stable reads while evaluating the block once" do
          calls = 0
          variables.set(:region) do
            calls += 1
            "stage-a"
          end
          view = preview
          expect(view.fetch(:region)).to eq("stage-a")
          expect(view.fetch(:region)).to eq("stage-a")
          expect(calls).to eq(1)
        end

        it "caches every key reached through a nested decision block once" do
          region_calls = 0
          endpoint_calls = 0
          host.set(:region) { region_calls += 1; "stage-a" }
          host.set(:endpoint) do
            endpoint_calls += 1
            "https://#{fetch(:region)}.example.com"
          end
          view = preview
          view.fetch(:endpoint)
          view.fetch(:endpoint)
          expect(endpoint_calls).to eq(1)
          expect(region_calls).to eq(1)
        end

        it "re-evaluates a block when its simulated input changes" do
          host.set(:region) { fetch(:region_input) }
          view = preview(region_input: "stage-a")
          expect(view.fetch(:region)).to eq("stage-a")
          view.set(:region_input, "stage-b")
          expect(view.fetch(:region)).to eq("stage-b")
        end
      end

      describe "multiple concurrent views" do
        before do
          define_deployment
        end

        it "lets several previews coexist with independent caches" do
          first = preview(region_input: "stage-a")
          second = preview(region_input: "stage-b")
          expect(first.fetch(:endpoint)).to eq("https://stage-a.example.com")
          expect(second.fetch(:endpoint)).to eq("https://stage-b.example.com")
          expect(first.fetch(:endpoint)).to eq("https://stage-a.example.com")
        end

        it "replays the original blocks even after the real fetch memoizes" do
          variables.set(:region_input, "prod")
          expect(variables.fetch(:endpoint)).to eq("https://prod.example.com")
          view = preview(region_input: "stage-a")
          expect(view.fetch(:endpoint)).to eq("https://stage-a.example.com")
          expect(view.dependencies(:endpoint)).to eq([:region])
        end
      end

      describe "nested fetch stays inside the view" do
        it "serves a block that fetches another variable from the same view" do
          define_deployment
          view = preview(region_input: "stage-a")
          expect(view.fetch(:endpoint)).to eq("https://stage-a.example.com")
          expect(variables.keys).not_to include(:region_input)
        end

        it "honors a view override for a variable reached through a block" do
          define_deployment
          view = preview(region: "forced")
          expect(view.fetch(:endpoint)).to eq("https://forced.example.com")
          expect(view.dependencies(:endpoint)).to eq([:region])
        end

        it "supports the default and block fallback of fetch" do
          view = preview
          expect(view.fetch(:missing, :fallback)).to eq(:fallback)
          other = preview
          expect(other.fetch(:missing) { :block_value }).to eq(:block_value)
        end
      end

      describe "dependency and definition inspection" do
        before do
          define_deployment
        end

        it "reports the direct dependencies of a variable" do
          view = preview(region_input: "stage-a")
          view.fetch(:endpoint)
          expect(view.dependencies(:endpoint)).to eq([:region])
          expect(view.dependencies(:region)).to eq([:region_input])
        end

        it "reports the full transitive dependency chain" do
          view = preview(region_input: "stage-a")
          view.fetch(:endpoint)
          expect(view.transitive_dependencies(:endpoint)).to eq([:region, :region_input])
        end

        it "exposes the source locations recorded by the configuration" do
          view = preview
          expect(view.source_locations(:endpoint)).to eq(
            variables.source_locations(:endpoint)
          )
        end

        it "lists the keys visible to the view, including overrides" do
          view = preview(region_input: "stage-a")
          expect(view.keys).to include(:endpoint, :region, :region_input)
          expect(view.key?(:endpoint)).to be(true)
          expect(view.key?(:unknown)).to be(false)
        end
      end

      describe "circular dependencies" do
        it "reports the full cycle path for two mutually dependent blocks" do
          host.set(:alpha) { fetch(:beta) }
          host.set(:beta) { fetch(:alpha) }
          view = preview
          expect { view.fetch(:alpha) }.to raise_error(
            Preview::CircularDependency
          ) do |error|
            expect(error.path).to eq([:alpha, :beta, :alpha])
          end
        end

        it "keeps the failed preview from writing anything back" do
          host.set(:alpha) { fetch(:beta) }
          host.set(:beta) { fetch(:alpha) }
          expect { preview.fetch(:alpha) }.to raise_error(Preview::CircularDependency)
          expect(variables.fetch_for(:alpha, nil)).to respond_to(:call)
          expect(variables.fetch_for(:beta, nil)).to respond_to(:call)
        end

        it "does not cache a half-resolved value after a failure" do
          variables.set(:boom) { raise "boom" }
          view = preview
          expect { view.fetch(:boom) }.to raise_error(RuntimeError, "boom")
          expect { view.fetch(:boom) }.to raise_error(RuntimeError, "boom")
        end
      end

      describe "legacy Variables behavior" do
        it "still memoizes a resolved block through peek and fetch" do
          variables.set(:key) { :value }
          expect(variables.peek(:key)).to eq(:value)
          expect(variables.fetch_for(:key, nil)).to eq(:value)
        end

        it "keeps unused-key bookkeeping driven only by real fetches" do
          variables.set(:key) { :value }
          preview.fetch(:key)
          expect(variables.unused_keys).to include(:key)
          variables.fetch(:key)
          expect(variables.unused_keys).not_to include(:key)
        end

        it "continues to expose trusted and untrusted keys" do
          variables.untrusted! { variables.set(:external, "x") }
          variables.set(:internal, "y")
          expect(variables.untrusted_keys).to include(:external)
          expect(variables.trusted_keys).to include(:internal)
        end
      end

      describe "Configuration and DSL integration" do
        it "is reachable from Configuration" do
          config.set(:region, "static")
          view = config.preview(region_input: "stage-a")
          expect(view).to be_a(Preview)
          expect(view.fetch(:region)).to eq("static")
        end

        it "is reachable through the DSL" do
          dsl = Class.new do
            include Capistrano::DSL
          end.new
          dsl.set(:region) { fetch(:region_input) }
          begin
            view = dsl.preview(region_input: "stage-a")
            expect(view.fetch(:region)).to eq("stage-a")
            expect(dsl.env.variables.keys).not_to include(:region_input)
          ensure
            Capistrano::Configuration.reset!
          end
        end
      end

      describe "end-to-end plan" do
        # Mirrors the deployment scenario: region is derived from a candidate
        # release region, and endpoint is derived from region. The tool peeks
        # the plan twice against stage-a, then the real deploy uses prod.
        it "previews twice on stage-a without treating it as the real value" do
          define_deployment

          first = preview(region_input: "stage-a")
          expect(first.fetch(:endpoint)).to eq("https://stage-a.example.com")

          second = preview(region_input: "stage-a")
          expect(second.fetch(:endpoint)).to eq("https://stage-a.example.com")

          expect(variables.keys).not_to include(:region_input)
          expect(variables.unused_keys).to include(:endpoint, :region)

          variables.set(:region_input, "prod")
          expect(variables.fetch(:endpoint)).to eq("https://prod.example.com")
          expect(variables.fetch(:region)).to eq("prod")

          after = preview(region_input: "stage-a")
          expect(after.fetch(:endpoint)).to eq("https://stage-a.example.com")
        end
      end

      describe "with validation rules" do
        let(:validated) { Configuration.new }

        it "enforces validators while resolving inside a preview" do
          validated.validate(:name) do |_, value|
            raise Capistrano::ValidationError, "too short" if value.length < 3
          end
          validated.set(:name) { "abc" }
          expect(validated.preview.fetch(:name)).to eq("abc")
          expect(validated.variables.original_value_for(:name)).to respond_to(:call)
        end

        it "raises when a preview value fails validation" do
          validated.validate(:name) do |_, value|
            raise Capistrano::ValidationError, "too short" if value.length < 3
          end
          validated.set(:name) { "x" }
          expect { validated.preview.fetch(:name) }.to raise_error(Capistrano::ValidationError)
        end
      end

      describe "callable shapes" do
        it "unwraps nested procs and lambdas without memoizing the config" do
          variables.set(:a) { -> { "deep" } }
          view = preview
          expect(view.fetch(:a)).to eq("deep")
          expect(variables.original_value_for(:a)).to respond_to(:call)
        end

        it "calls a Question callable the same way a real fetch would", capture_io: true do
          question = Configuration::Question.new(:branch, "main")
          variables.set(:branch, question)
          expect(preview.fetch(:branch)).to eq("main")
          expect(variables.original_value_for(:branch)).to be_a(Question)
        end
      end
    end
  end
end
