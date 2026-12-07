# frozen_string_literal: true
require 'support'
require 'mustermann/expander'

describe Mustermann::Expander do
  it 'expands a pattern' do
    expander = Mustermann::Expander.new("/:foo.jpg")
    expander.expand(foo: 42).should be == "/42.jpg"
  end

  it 'expands multiple patterns' do
    expander = Mustermann::Expander.new << "/:foo.:ext" << "/:foo"
    expander.expand(foo: 42, ext: 'jpg').should be == "/42.jpg"
    expander.expand(foo: 23).should be == "/23"
  end

  it 'supports setting pattern options' do
    expander = Mustermann::Expander.new(type: :rails) << "/:foo(.:ext)" << "/:bar"
    expander.expand(foo: 42, ext: 'jpg').should be == "/42.jpg"
    expander.expand(foo: 42).should be == "/42"
  end

  it 'supports combining different pattern styles' do
    expander = Mustermann::Expander.new << Mustermann.new("/:foo(.:ext)", type: :rails) << Mustermann.new("/:bar", type: :sinatra)
    expander.expand(foo: 'pony', ext: 'jpg').should be == '/pony.jpg'
    expander.expand(bar: 23).should be == "/23"
  end

  it 'ignores nil values' do
    expander = Mustermann::Expander.new << Mustermann.new("/:foo(.:ext)?")
    expander.expand(foo: 'pony', ext: nil).should be == '/pony'
  end

  it 'supports splat' do
    expander = Mustermann::Expander.new << Mustermann.new("/foo/*/baz")
    expander.expand(splat: 'bar').should be == '/foo/bar/baz'
  end

  it 'supports multiple splats' do
    expander = Mustermann::Expander.new << Mustermann.new("/foo/*/bar/*")
    expander.expand(splat: [123, 456]).should be == '/foo/123/bar/456'
  end

  it 'supports identity patterns' do
    expander = Mustermann::Expander.new('/:foo', type: :identity)
    expander.expand.should be == '/:foo'
  end

  it 'supports adding an expander to another expander' do
    inner   = Mustermann::Expander.new('/:foo')
    expander = Mustermann::Expander.new << inner
    expander.expand(foo: 'bar').should be == '/bar'
  end

  describe :additional_values do
    context "illegal value" do
      example { expect { Mustermann::Expander.new(additional_values: :foo) }.to raise_error(ArgumentError) }
      example { expect { Mustermann::Expander.new('/').expand(:foo, a: 10) }.to raise_error(ArgumentError) }
    end

    context :raise do
      subject(:expander) { Mustermann::Expander.new('/:a', additional_values: :raise) }
      example { expander.expand(a: ?a).should be == '/a' }
      example { expect { expander.expand(a: ?a, b: ?b) }.to raise_error(Mustermann::ExpandError) }
      example { expect { expander.expand(b: ?b) }.to raise_error(Mustermann::ExpandError) }
    end

    context :ignore do
      subject(:expander) { Mustermann::Expander.new('/:a', additional_values: :ignore) }
      example { expander.expand(a: ?a).should be == '/a' }
      example { expander.expand(a: ?a, b: ?b).should be == '/a' }
      example { expect { expander.expand(b: ?b) }.to raise_error(Mustermann::ExpandError) }
      example { expect { expander.expand(b: ?b, c: []) }.to raise_error(Mustermann::ExpandError) }
      example { expect { expander.expand(b: ?b, c: [], d: ?d) }.to raise_error(Mustermann::ExpandError) }
    end

    context :append do
      subject(:expander) { Mustermann::Expander.new('/:a', additional_values: :append) }
      example { expander.expand(a: ?a).should be == '/a' }
      example { expander.expand(a: ?a, b: ?b).should be == '/a?b=b' }
      example { expect { expander.expand(b: ?b) }.to raise_error(Mustermann::ExpandError) }
    end
  end

  describe :cast do
    subject(:expander) { Mustermann::Expander.new('/:a(/:b)?') }

    example { expander.cast          { "FOOBAR"          }.expand(a: "foo")           .should be == "/FOOBAR"   }
    example { expander.cast          { |v| v.upcase      }.expand(a: "foo")           .should be == "/FOO"      }
    example { expander.cast          { |v| v.upcase      }.expand(a: "foo", b: "bar") .should be == "/FOO/BAR"  }
    example { expander.cast(:a)      { |v| v.upcase      }.expand(a: "foo", b: "bar") .should be == "/FOO/bar"  }
    example { expander.cast(:a, :b)  { |v| v.upcase      }.expand(a: "foo", b: "bar") .should be == "/FOO/BAR"  }
    example { expander.cast(Integer) { |k,v| "#{k}_#{v}" }.expand(a: "foo", b: 42)    .should be == "/foo/b_42" }

    example do
      expander.cast(:a) { |v| v.upcase   }
      expander.cast(:b) { |v| v.downcase }
      expander.expand(a: "fOo", b: "bAr").should be == "/FOO/bar"
    end
  end

  describe :cast_collisions do
    subject(:expander) do
      Mustermann::Expander.new('/resources/:id').tap do |e|
        e.cast(:old)   { |_key, value| { id: value } }
        e.cast(:fresh) { |_key, value| { id: value } }
      end
    end

    example 'merges two sources casting to the same value into one entry' do
      expander.expand(old: 7, fresh: 7).should be == '/resources/7'
    end

    example 'does not append the merged entry as a duplicate query string' do
      appending = Mustermann::Expander.new('/resources/:id', additional_values: :append).tap do |e|
        e.cast(:old)   { |_key, value| { id: value } }
        e.cast(:fresh) { |_key, value| { id: value } }
      end
      appending.expand(old: 7, fresh: 7).should be == '/resources/7'
    end

    example 'raises a CastError instead of relying on hash order' do
      expect { expander.expand(old: 1, fresh: 2) }.to raise_error(Mustermann::CastError)
      expect { expander.expand(fresh: 2, old: 1) }.to raise_error(Mustermann::CastError)
    end

    example 'reports the conflicting sources and the target key on the error' do
      expander.expand(old: 1, fresh: 2)
    rescue Mustermann::CastError => error
      error.key.should be == :id
      error.sources.should be == { old: 1, fresh: 2 }
      error.values.should be == { old: 1, fresh: 2 }
    end

    example 'keeps the original values available on the error' do
      expander.expand(old: 1, fresh: 2)
    rescue Mustermann::CastError => error
      error.original_values.should be == { old: 1, fresh: 2 }
    end

    example 'reports which cast entries are used by the expanded pattern' do
      expander.expand(old: 1, fresh: 2)
    rescue Mustermann::CastError => error
      error.used_keys.should be == [:id]
      error.should be_used
      error.should be_a(Mustermann::ExpandError)
    end

    example 'scopes used_keys to the actually selected template' do
      multi = Mustermann::Expander.new('/resources/:id', '/other/:name').tap do |e|
        e.cast(:old)   { |_key, value| { id: value } }
        e.cast(:fresh) { |_key, value| { id: value } }
        e.cast(:who)   { |_key, value| { name: value } }
      end
      multi.expand(old: 1, fresh: 2, who: 'x')
    rescue Mustermann::CastError => error
      error.used_keys.should be == [:id]
      error.message.should include(':id')
    end

    example 'marks a conflicting key not captured by any pattern as unused' do
      extra = Mustermann::Expander.new('/keep/:keep').tap do |e|
        e.cast(:old)   { |_key, value| { unused: value } }
        e.cast(:fresh) { |_key, value| { unused: value } }
        e.cast(:keep)  { |_key, value| { keep: value } }
      end
      extra.expand(old: 1, fresh: 2, keep: 'z')
    rescue Mustermann::CastError => error
      error.key.should be == :unused
      error.should_not be_used
      error.used_keys.should be == [:keep]
    end

    example 'still tolerates conflicts in expandable?' do
      expander.expandable?(old: 1, fresh: 2).should be == true
    end

    context 'cast_collisions: :ignore' do
      subject(:expander) do
        Mustermann::Expander.new('/resources/:id', cast_collisions: :ignore).tap do |e|
          e.cast(:old)   { |_key, value| { id: value } }
          e.cast(:fresh) { |_key, value| { id: value } }
        end
      end

      example 'keeps the legacy last-write-wins merge' do
        expander.expand(old: 1, fresh: 2).should be == '/resources/2'
      end
    end

    context 'illegal value' do
      example { expect { Mustermann::Expander.new(cast_collisions: :foo) }.to raise_error(ArgumentError) }
    end
  end

  describe :== do
    example { Mustermann::Expander.new('/foo')               .should     be == Mustermann::Expander.new('/foo') }
    example { Mustermann::Expander.new('/foo')               .should_not be == Mustermann::Expander.new('/bar') }
    example { Mustermann::Expander.new('/foo', type: :rails) .should     be == Mustermann::Expander.new('/foo', type: :rails) }
    example { Mustermann::Expander.new('/foo', type: :rails) .should_not be == Mustermann::Expander.new('/foo', type: :sinatra) }
  end

  describe :hash do
    example { Mustermann::Expander.new('/foo')               .hash.should     be == Mustermann::Expander.new('/foo').hash }
    example { Mustermann::Expander.new('/foo')               .hash.should_not be == Mustermann::Expander.new('/bar').hash }
    example { Mustermann::Expander.new('/foo', type: :rails) .hash.should     be == Mustermann::Expander.new('/foo', type: :rails).hash }
    example { Mustermann::Expander.new('/foo', type: :rails) .hash.should_not be == Mustermann::Expander.new('/foo', type: :sinatra).hash }
  end

  describe :eql? do
    example { Mustermann::Expander.new('/foo')               .should     be_eql Mustermann::Expander.new('/foo') }
    example { Mustermann::Expander.new('/foo')               .should_not be_eql Mustermann::Expander.new('/bar') }
    example { Mustermann::Expander.new('/foo', type: :rails) .should     be_eql Mustermann::Expander.new('/foo', type: :rails) }
    example { Mustermann::Expander.new('/foo', type: :rails) .should_not be_eql Mustermann::Expander.new('/foo', type: :sinatra) }
  end

  describe :inspect do
    example('single pattern') do
      Mustermann::Expander.new('/:name').inspect.should be == '#<Mustermann::Expander: "/:name">'
    end

    example('multiple patterns') do
      Mustermann::Expander.new('/:name', '/:name.:ext').inspect.should be == '#<Mustermann::Expander: "/:name", "/:name.:ext">'
    end

    example('empty expander') do
      Mustermann::Expander.new.inspect.should be == '#<Mustermann::Expander>'
    end
  end

  describe :pretty_print do
    example('single pattern') do
      PP.pp(Mustermann::Expander.new('/:name'), +'').chomp.should be == '#<Mustermann::Expander "/:name">'
    end

    example('multiple patterns') do
      PP.pp(Mustermann::Expander.new('/:name', '/:name.:ext'), +'').chomp.should be == '#<Mustermann::Expander "/:name", "/:name.:ext">'
    end

    example('empty expander') do
      PP.pp(Mustermann::Expander.new, +'').chomp.should be == '#<Mustermann::Expander>'
    end
  end

  describe :equal? do
    example { Mustermann::Expander.new('/foo')               .should_not be_equal Mustermann::Expander.new('/foo') }
    example { Mustermann::Expander.new('/foo')               .should_not be_equal Mustermann::Expander.new('/bar') }
    example { Mustermann::Expander.new('/foo', type: :rails) .should_not be_equal Mustermann::Expander.new('/foo', type: :rails) }
    example { Mustermann::Expander.new('/foo', type: :rails) .should_not be_equal Mustermann::Expander.new('/foo', type: :sinatra) }
  end
end
