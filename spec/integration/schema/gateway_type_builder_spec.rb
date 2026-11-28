# frozen_string_literal: true

require 'spec_helper'

RSpec.describe 'Gateway-level schema type inference', :sqlite, postgres: false, mysql: false do
  let(:sqlite_uri) { defined?(JRUBY_VERSION) ? 'jdbc:sqlite:' : 'sqlite::memory:' }

  let(:statuses) { { 0 => :draft, 1 => :published }.freeze }

  # A gateway-scoped builder: it overrides the :status column and delegates
  # every other column to the default builder of the actual gateway
  let(:type_builder_option) {
    ->(default_builder) { ColumnTypeBuilder.new(default_builder, status: type_pair(statuses)) }
  }

  # An explicit, relation-declared column must never be touched by inference
  let(:relation_class) {
    klass = Class.new(ROM::Relation[:sql]) do
      schema(:articles, infer: true) do
        attribute :priority, ROM::SQL::Types::Integer
      end
    end
    stub_const('Test::Articles', klass)
    klass
  }

  def create_database
    database = Sequel.connect(sqlite_uri)
    database.create_table(:articles) do
      primary_key :id
      Integer :status, null: false
      Integer :priority, null: false
      String :title, null: false
    end
    database
  end

  def build_container(gateway)
    config = ROM::Configuration.new(default: gateway)
    config.register_relation(relation_class)
    ROM.container(config)
  end

  def type_pair(mapping)
    [
      Dry.Types.Constructor(Symbol) { |value| mapping.fetch(value) },
      Dry.Types.Constructor(Integer) { |value| mapping.invert.fetch(value) }
    ]
  end

  describe 'inferred vs explicitly declared attributes' do
    let(:database) { create_database }
    let(:gateway) { ROM::SQL::Gateway.new(database, type_builder: type_builder_option) }

    it 'uses the gateway builder for inferred columns and keeps explicit types' do
      schema = build_container(gateway).relations[:articles].schema

      expect(schema[:status].to_read_type.(0)).to be(:draft)
      expect(schema[:status].to_write_type.(:published)).to be(1)
      expect(schema[:priority].unwrap.type.primitive).to be(Integer)
      expect(schema[:title].unwrap.type.primitive).to be(String)
    end

    it 'falls back to the default behavior when no gateway builder is configured' do
      plain_gateway = ROM::SQL::Gateway.new(Sequel.connect(sqlite_uri))
      database = plain_gateway.connection
      database.create_table(:articles) do
        primary_key :id
        Integer :status, null: false
        Integer :priority, null: false
        String :title, null: false
      end

      schema = build_container(plain_gateway).relations[:articles].schema

      expect(schema[:status].unwrap.type.primitive).to be(Integer)
    end

    it 'does not pass the type builder through to sequel connection options' do
      expect(gateway.options).to_not have_key(:type_builder)
      expect(gateway.type_builder).to be(type_builder_option)
    end
  end

  describe 'derived queries and write commands' do
    let(:database) { create_database }
    let(:gateway) { ROM::SQL::Gateway.new(database, type_builder: type_builder_option) }

    before do
      database[:articles].insert(id: 1, status: 0, priority: 2, title: 'hello')
    end

    it 'reads through the gateway rules from a derived query' do
      articles = build_container(gateway).relations[:articles]

      tuple = articles.where { id > 0 }.select(:id, :status, :priority, :title).one

      expect(tuple[:status]).to be(:draft)
      expect(tuple[:priority]).to be(2)
      expect(tuple[:title]).to eql('hello')
    end

    it 'converts domain values back to integers through a derived write command' do
      articles = build_container(gateway).relations[:articles]
      create = articles.command(:create)

      created = create.call(id: 2, status: :published, priority: 1, title: 'world')

      expect(database[:articles].where(id: 2).first[:status]).to be(1)
      expect(created[:status]).to be(:published)
    end
  end

  describe 'two gateways sharing the same table and relation definition' do
    let(:mapped_database) { create_database }
    let(:plain_database) { create_database }

    let(:mapped_gateway) {
      ROM::SQL::Gateway.new(mapped_database, type_builder: type_builder_option)
    }
    let(:plain_gateway) { ROM::SQL::Gateway.new(plain_database) }

    before do
      mapped_database[:articles].insert(id: 1, status: 0, priority: 2, title: 'mapped')
      plain_database[:articles].insert(id: 1, status: 1, priority: 2, title: 'plain')
    end

    it 'keeps each gateway rule isolated even though table names match' do
      # the shared schema definition is loaded through the gateways in
      # opposite order (plain second, mapped first)
      mapped_container = build_container(mapped_gateway)
      plain_container = build_container(plain_gateway)

      mapped_tuple = mapped_container.relations[:articles].where(id: 1).one
      plain_tuple = plain_container.relations[:articles].where(id: 1).one

      expect(mapped_tuple[:status]).to be(:draft)
      expect(plain_tuple[:status]).to be(1)

      # raw values stay integers in both databases
      expect(mapped_database[:articles].first[:status]).to be(0)
      expect(plain_database[:articles].first[:status]).to be(1)
    end

    it 'does not re-infer an untouched gateway when the other one is refreshed' do
      mapped_container = build_container(mapped_gateway)
      plain_container = build_container(plain_gateway)

      refreshed_builder = ->(default_builder) {
        ColumnTypeBuilder.new(
          default_builder,
          status: type_pair(statuses),
          priority: type_pair(1 => :low, 2 => :high)
        )
      }
      mapped_gateway.set_type_builder(refreshed_builder)

      # re-establish the same-named relation/query with the refreshed config
      refreshed_articles = build_container(mapped_gateway).relations[:articles]
      refreshed_tuple = refreshed_articles.where(id: 1).one

      # the refreshed gateway maps the inferred column, while the column the
      # relation declared explicitly is still not overridden
      expect(refreshed_tuple[:status]).to be(:draft)
      expect(refreshed_tuple[:priority]).to be(2)

      # the other gateway keeps its original results and does not re-infer
      expect(plain_container.relations[:articles].where(id: 1).one[:status]).to be(1)
      expect(build_container(plain_gateway).relations[:articles].where(id: 1).one[:status]).to be(1)
      expect(mapped_container.relations[:articles].where(id: 1).one[:status]).to be(:draft)
    end

    it 'restores the default behavior when the builder is reset to nil' do
      mapped_gateway.set_type_builder(nil)

      tuple = build_container(mapped_gateway).relations[:articles].where(id: 1).one

      expect(tuple[:status]).to be(0)
    end
  end

  # Generic column => [read_type, write_type] builder, columns without a
  # mapping are resolved by the gateway's default database-specific builder
  class ColumnTypeBuilder
    def initialize(default_builder, mapping)
      @default_builder = default_builder
      @mapping = mapping
    end

    def call(name:, **column)
      return @default_builder.call(name: name, **column) unless @mapping.key?(name)

      read_type, write_type = @mapping.fetch(name)
      type = write_type.meta(read: read_type)
      column[:allow_null] ? type.optional : type
    end
  end
end

