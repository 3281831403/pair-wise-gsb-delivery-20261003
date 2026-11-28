# frozen_string_literal: true

require 'rom/sql/gateway'

RSpec.describe ROM::SQL::Gateway, '#initialize' do
  subject(:gateway) do
    ROM::SQL::Gateway.new(uri)
  end

  context 'with option hash' do
    let(:uri) do
      { adapter: 'sqlite',
        database: ':memory:' }
    end

    it 'establishes connection' do
      skip 'it is not supported by jruby' if jruby?
      expect(gateway.connection).to be_instance_of(Sequel::SQLite::Database)
    end
  end

  describe ':type_builder option', :sqlite do
    let(:connection) { Sequel.connect('sqlite::memory:') }
    let(:default_builder) { ROM::SQL::Schema::TypeBuilder[:sqlite] }
    let(:custom_builder) { double('type_builder') }
    let(:factory) { ->(builder) { expect(builder).to be(default_builder); custom_builder } }

    it 'keeps the option out of sequel options but exposes the builder' do
      gateway = ROM::SQL::Gateway.new(connection, type_builder: factory)

      expect(gateway.options).to_not have_key(:type_builder)
      expect(gateway.type_builder).to be(factory)
    end

    it 'resolves the builder with the default builder for the database type' do
      gateway = ROM::SQL::Gateway.new(connection, type_builder: factory)

      expect(gateway.schema_type_builder).to be(custom_builder)
    end

    it 'uses the default builder when no option is given' do
      gateway = ROM::SQL::Gateway.new(connection)

      expect(gateway.schema_type_builder).to be(default_builder)
    end

    it 'allows refreshing the builder and restores defaults with nil' do
      gateway = ROM::SQL::Gateway.new(connection, type_builder: factory)
      expect(gateway.schema_type_builder).to be(custom_builder)

      replacement = double('replacement_type_builder')
      gateway.set_type_builder(->(_builder) { replacement })
      expect(gateway.schema_type_builder).to be(replacement)

      gateway.set_type_builder(nil)
      expect(gateway.schema_type_builder).to be(default_builder)
    end
  end
end
