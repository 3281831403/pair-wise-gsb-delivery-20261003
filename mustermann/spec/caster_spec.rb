# frozen_string_literal: true
require 'support'
require 'mustermann/caster'

describe Mustermann::Caster do
  subject(:caster) { Mustermann::Caster.new }

  example 'returns the hash unchanged when no casts are registered' do
    caster.cast(foo: 'bar').should be == { foo: 'bar' }
  end

  example 'replaces a value with the block result' do
    caster.register(:foo) { |value| value.upcase }
    caster.cast(foo: 'bar').should be == { foo: 'BAR' }
  end

  example 'replaces a key/value pair with a returned hash' do
    caster.register(:foo) { |value| { bar: value.upcase } }
    caster.cast(foo: 'hello', baz: 'world').should be == { bar: 'HELLO', baz: 'world' }
  end

  example 'keeps the pair when the block returns false or nil' do
    caster.register(:foo) { nil }
    caster.cast(foo: 'bar').should be == { foo: 'bar' }
  end

  example 'matches against values for non-symbol matchers' do
    caster.register(Integer) { |key, value| "#{key}_#{value}" }
    caster.cast(a: 'foo', b: 42).should be == { a: 'foo', b: 'b_42' }
  end
end
