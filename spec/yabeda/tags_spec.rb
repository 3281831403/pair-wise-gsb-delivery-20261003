# frozen_string_literal: true

RSpec.describe Yabeda::Tags do
  describe ".build" do
    subject(:result) { described_class.build(tags, group) }

    let(:tags) { { controller: "foo" } }
    let(:group) { nil }

    context "when default tags are not set" do
      it { is_expected.to eq(controller: "foo") }
    end

    context "when default tags are set" do
      before do
        Yabeda.configure do
          default_tag :environment, "test"
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      it { is_expected.to eq(environment: "test", controller: "foo") }
    end

    context "when default tags and passing tags the same" do
      before do
        Yabeda.configure do
          default_tag :controller, "default"
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      it { is_expected.to eq(controller: "foo") }
    end

    context "when default tags and temporary tags are set" do
      before do
        Yabeda.configure do
          default_tag :controller, "default"
          default_tag :action, "whatever"
          default_tag :format, "html"
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      let(:tags) { { controller: "foo", id: "100500" } }

      it "overwrites default tags but not metric tags", :aggregate_failures do
        Yabeda.with_tags(controller: "bar", format: "json", q: "test") do
          expect(result).to eq controller: "foo", action: "whatever", format: "json", id: "100500", q: "test"
        end
      end

      it "don't use temporary tags outside with_tags block" do
        Yabeda.with_tags(controller: "bar", format: "json", q: "test") do
          # What happened in with_tags stays in with_tags
        end
        expect(result).to eq controller: "foo", action: "whatever", format: "html", id: "100500"
      end

      it "permits nesting with_tags" do
        Yabeda.with_tags(action: "index") do
          Yabeda.with_tags(format: "json") do
            expect(result).to include(format: "json", action: "index")
          end
        end
      end

      it "restores previous with_tags after nesting" do
        Yabeda.with_tags(action: "index") do
          Yabeda.with_tags(format: "json") {}
          expect(result).to include(format: "html", action: "index")
        end
      end
    end

    context "when group tags are set" do
      let(:group) { :foo }

      before do
        Yabeda.configure do
          default_tag :bar, "baz", group: :foo
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      it { is_expected.to eq(controller: "foo", bar: "baz") }
    end

    context "when tag values are mutable strings" do
      let(:tags) { { controller: "foo".dup } }

      it "returns independent string values" do
        result[:controller].replace("bar")

        expect(tags[:controller]).to eq("foo")
        expect(result[:controller]).to eq("bar")
      end
    end

    context "when a default tag value is a mutable string" do
      let(:region) { "east".dup }
      let(:tags) { {} }

      before do
        default_region = region
        Yabeda.configure do
          default_tag :region, default_region
        end
        Yabeda.configure! unless Yabeda.already_configured?
      end

      it "snapshots the value when tags are built" do
        result
        region.replace("west")

        expect(result).to eq(region: "east")
      end
    end
  end
end
