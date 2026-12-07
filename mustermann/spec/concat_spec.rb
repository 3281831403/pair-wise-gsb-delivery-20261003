# frozen_string_literal: true
require 'support'
require 'mustermann'

describe Mustermann::Concat do
  describe Mustermann::Concat::Native do
    context "sinatra + sinatra" do
      subject(:pattern) { Mustermann.new("/:foo") +  Mustermann.new("/:bar") }
      its(:class) { should be == Mustermann::Sinatra }
      its(:to_s)  { should be == "/{foo}/{bar}" }
    end

    context "sinatra + string" do
      subject(:pattern) { Mustermann.new("/:foo") +  "/:bar" }
      its(:class) { should be == Mustermann::Sinatra }
      its(:to_s)  { should be == "/{foo}/\\:bar" }
    end

    context "regular + regular" do
      subject(:pattern) { Mustermann.new(/foo/) +  Mustermann.new(/bar/) }
      its(:class) { should be == Mustermann::Regular }
      its(:to_s)  { should be == "foobar" }
    end

    context "sinatra + rails" do
      subject(:pattern) { Mustermann.new("/:foo") +  Mustermann.new("/:bar", type: :rails) }
      its(:class) { should be == Mustermann::Sinatra }
      its(:to_s)  { should be == "/{foo}/{bar}" }
    end

    context "sinatra + flask" do
      subject(:pattern) { Mustermann.new("/:foo") +  Mustermann.new("/<bar>", type: :flask) }
      its(:class) { should be == Mustermann::Sinatra }
      its(:to_s)  { should be == "/{foo}/{bar}" }
    end

    context "sinatra + flask (typed)" do
      subject(:pattern) { Mustermann.new("/:foo") +  Mustermann.new("/<int:bar>", type: :flask) }
      its(:class) { should be == Mustermann::Concat }
      its(:to_s)  { should be == '(sinatra:"/:foo" + flask:"/<int:bar>")' }
    end

    context "sinatra + sinatra (different options)" do
      subject(:pattern) { Mustermann.new("/:foo") +  Mustermann.new("/:bar", uri_decode: false) }
      its(:class) { should be == Mustermann::Concat }
      its(:to_s)  { should be == '(sinatra:"/:foo" + sinatra:"/:bar")' }
    end

    context "sinatra + rails (different options)" do
      subject(:pattern) { Mustermann.new("/:foo") +  Mustermann.new("/:bar", type: :rails, uri_decode: false) }
      its(:class) { should be == Mustermann::Concat }
      its(:to_s)  { should be == '(sinatra:"/:foo" + rails:"/:bar")' }
    end

    context "sinatra + rails (different options) + sinatra" do
      subject(:pattern) { Mustermann.new("/:foo") +  Mustermann.new("/:bar", type: :rails, uri_decode: false) + Mustermann.new("/:baz") }
      its(:class) { should be == Mustermann::Concat }
      its(:to_s)  { should be == '(sinatra:"/:foo" + rails:"/:bar" + sinatra:"/:baz")' }
    end

    context "sinatra + (sinatra + regular)" do
      subject(:pattern) { Mustermann.new("/foo") + (Mustermann.new("/bar") + Mustermann.new(/baz/)) }
      its(:class) { should be == Mustermann::Concat }
      its(:to_s)  { should be == '(sinatra:"/foo/bar" + regular:"baz")' }
    end

    context "sinatra + (sinatra + rails (different options) + sinatra)" do
      subject(:pattern) { Mustermann.new("/foo") + (Mustermann.new("/bar") + Mustermann.new("/baz", type: :rails, uri_decode: false) + Mustermann.new("/boo")) }
      its(:class) { should be == Mustermann::Concat }
      its(:to_s)  { should be == '(sinatra:"/foo/bar" + hybrid:"/baz/boo")' }
    end

    context "rails with Integer capture + sinatra with Symbol capture" do
      subject(:pattern) { Mustermann.new("/:a", type: :rails, capture: Integer) + Mustermann.new("/:b", capture: Symbol) }
      its(:class) { should be == Mustermann::Hybrid }
      its(:to_s)  { should be == '/{a}/{b}'         }
      example { subject.params("/42/foo").should be == { "a" => 42, "b" => :foo } }
      example { subject.params("/foo/bar").should be_nil }
    end
  end

  subject(:pattern) { Mustermann::Concat.new("/:foo", "/:bar") }

  describe :=== do
    example { (pattern === "/foo/bar")  .should be true  }
    example { (pattern === "/foo/bar/") .should be false }
    example { (pattern === "/foo")      .should be false }
  end

  describe :match do
    it { should match("/foo/bar").capturing(foo: "foo", bar: "bar") }
    it { should_not match("/foo/bar/") }
    it { should_not match("/foo/") }
  end

  describe :params do
    example { pattern.params("/foo/bar")  .should be == { "foo" => "foo", "bar" => "bar" }}
    example { pattern.params("/foo/bar/") .should be_nil }
    example { pattern.params("/foo")      .should be_nil }
  end

  describe :peek do
    example { pattern.peek("/foo/bar/baz")  .should be == "/foo/bar" }
    example { pattern.peek("/foo")          .should be_nil }
  end

  describe :peek_params do
    example { pattern.peek_params("/foo/bar/baz")  .should be == [{ "foo" => "foo", "bar" => "bar" }, 8]}
    example { pattern.peek_params("/foo")          .should be_nil }
  end

  describe :peek_match do
    example { pattern.peek_match("/foo/bar/baz").to_s .should be == "/foo/bar" }
    example { pattern.peek_match("/foo")              .should be_nil }
  end

  describe :peek_size do
    example { pattern.peek_size("/foo/bar/baz")  .should be == 8 }
    example { pattern.peek_size("/foo")          .should be_nil }
  end

  describe :expand do
    it { should expand(foo: :bar, bar: :foo)                    .to('/bar/foo')        }
    it { should expand(:append, foo: :bar, bar: :foo, baz: 42)  .to('/bar/foo?baz=42') }
    it { should_not expand(foo: :bar) }
  end

  describe :to_templates do
    subject(:pattern) { Mustermann::Concat.new("/:foo|:bar", "(/:baz)?") }
    it { should generate_template("/{foo}/{baz}") }
    it { should generate_template("{bar}/{baz}") }
    it { should generate_template("/{foo}") }
    it { should generate_template("{bar}") }
  end

  describe "boundary resolution" do
    let(:prefix) { Mustermann.new("/x/*rest") }
    let(:suffix) { Mustermann.new("/end", uri_decode: false) }
    let(:pattern) { Mustermann::Concat.new(prefix, suffix, backtrack: true) }

    it "resolves ambiguous boundaries by default and can be switched off" do
      expect(pattern.peek_match("/x/end/y/end").params).to eq("rest" => "end/y")
      expect(Mustermann::Concat.new(prefix, suffix, strategy: :off).peek_match("/x/end/y/end")).to be_nil
    end

    it "tries later boundaries and captures from the selected position" do
      match = pattern.peek_match("/x/end/y/end")
      expect(match.to_s).to eq("/x/end/y/end")
      expect(match.params).to eq("rest" => "end/y")
      expect(match.boundaries).to eq([8, 12])
      expect(match.status).to eq(:matched)
      expect(pattern.params("/x/end/y/end")).to eq("rest" => "end/y")
    end

    it "keeps peek params, post_match and part post_matches on the selected split" do
      string = "/x/end/y/end/more/end"
      match  = pattern.peek_match(string)
      params, size = pattern.peek_params(string)

      expect(match.to_s).to eq("/x/end/y/end")
      expect(match.post_match).to eq("/more/end")
      expect(size).to eq(match.to_s.size)
      expect(params).to eq(match.params)
      expect(match.parts.first.post_match).to eq("/end/more/end")
      expect(match.diagnostics.attempts).to be <= match.diagnostics.max_attempts
    end

    it "chooses deterministically between multiple legal boundaries" do
      string = "/x/end/y/end/more/end"

      expect(pattern.peek_params(string).first).to eq("rest" => "end/y")
      expect(Mustermann::Concat.new(prefix, suffix, strategy: :shortest).peek_params(string).first).to eq("rest" => "end/y")
      expect(Mustermann::Concat.new(prefix, suffix, strategy: :longest).peek_params(string).first).to eq("rest" => "end/y/end/more")
    end

    it "reports an explicit status when the attempt limit is exhausted" do
      limited = Mustermann::Concat.new(prefix, suffix, backtrack: true, max_attempts: 1)
      result  = limited.resolve("/x/end/y/end")

      expect(result.status).to eq(:limit_exceeded)
      expect(result.limit_exceeded?).to be true
      expect(result.diagnostics.attempts).to be <= 1
      expect(limited.peek_match("/x/end/y/end")).to be_nil
      expect(limited.last_diagnostics.status).to eq(:limit_exceeded)
    end

    it "returns the same diagnostics for the same request without resolving again" do
      pattern.peek_match("/x/end/y/end")
      diagnostics = pattern.last_diagnostics

      expect(pattern.diagnostics_for("/x/end/y/end")).to equal(diagnostics)
      expect(pattern.last_diagnostics.attempts).to eq(diagnostics.attempts)
    end

    it "supports resolution options given to the matching call" do
      expect(pattern.peek_match("/x/end/y/end", strategy: :longest).params).to eq("rest" => "end/y")
    end

    it "raises only when configured to do so" do
      limited = Mustermann::Concat.new(prefix, suffix, backtrack: true, max_attempts: 1, on_limit: :raise)
      expect { limited.peek_match("/x/end/y/end") }.to raise_error(Mustermann::Concat::AttemptLimitError)
    end
  end
end
