# frozen_string_literal: true
require "spec_helper"

describe "GraphQL subscriptions with type-tagged custom scalar arguments" do
  # Application value for an identifier scalar: a numeric code.
  class IdentifierCode
    attr_reader :number

    def initialize(number)
      @number = number
    end

    # Both application types render the exact same wire text ("007"), which is
    # precisely the ambiguity the persisted type tag has to disambiguate.
    def to_s
      @number.to_s.rjust(3, "0")
    end

    def ==(other)
      other.is_a?(IdentifierCode) && other.number == @number
    end
  end

  # Application value for a label scalar: a literal textual tag.
  class LabelTag
    attr_reader :text

    def initialize(text)
      @text = text
    end

    def to_s
      @text
    end

    def ==(other)
      other.is_a?(LabelTag) && other.text == @text
    end
  end

  # A scalar whose application value is a numeric identifier. It renders the
  # same wire text as `LabelScalar` ("007"), so without a type tag their
  # subscription topics would be indistinguishable.
  class IdentifierScalar < GraphQL::Schema::Scalar
    description "A numeric identifier encoded as zero-padded text"

    def self.coerce_input(value, _ctx)
      IdentifierCode.new(Integer(value))
    end

    def self.coerce_result(value, _ctx)
      value.to_s
    end
  end

  # A scalar whose application value is a literal label. It keeps "007" as a
  # string-like value rather than a number.
  class LabelScalar < GraphQL::Schema::Scalar
    description "A literal textual label"

    def self.coerce_input(value, _ctx)
      LabelTag.new(String(value))
    end

    def self.coerce_result(value, _ctx)
      value.to_s
    end
  end

  class ScalarFilterInput < GraphQL::Schema::InputObject
    # Both fields accept the same alias so a nested value can also collide on text.
    argument :identifier, IdentifierScalar, required: false
    argument :label, LabelScalar, required: false
  end

  # Subscription records, captured by every resolver so tests can observe the
  # actual application-level type each argument was coerced to.
  RESOLVED_ARGUMENTS = []

  class NumberedItemSubscription < GraphQL::Schema::Subscription
    argument :identifier, IdentifierScalar, required: false
    argument :filter, ScalarFilterInput, required: false
    argument :codes, [IdentifierScalar], required: false

    field :value, String, null: false

    def update(identifier: nil, filter: nil, codes: nil)
      RESOLVED_ARGUMENTS << {
        subscription: :numbered,
        identifier: identifier,
        identifier_class: identifier&.class,
        nested_identifier: filter&.[](:identifier),
        nested_identifier_class: filter&.[](:identifier)&.class,
        codes: codes,
        code_classes: codes&.map(&:class),
      }
      { value: "numbered-#{identifier || filter&.[](:identifier)}" }
    end
  end

  class LabelledItemSubscription < GraphQL::Schema::Subscription
    argument :label, LabelScalar, required: false
    argument :filter, ScalarFilterInput, required: false

    field :value, String, null: false

    def update(label: nil, filter: nil)
      RESOLVED_ARGUMENTS << {
        subscription: :labelled,
        label: label,
        label_class: label&.class,
        nested_label: filter&.[](:label),
        nested_label_class: filter&.[](:label)&.class,
      }
      { value: "labelled-#{label || filter&.[](:label)}" }
    end
  end

  class SubscriptionRoot < GraphQL::Schema::Object
    field :numbered_item, subscription: NumberedItemSubscription
    field :labelled_item, subscription: LabelledItemSubscription
  end

  class QueryRoot < GraphQL::Schema::Object
    field :dummy, Integer
  end

  # A subscriptions backend that serializes everything through
  # `GraphQL::Subscriptions::Serialize`, mimicking a shared store (Redis, a
  # database, ...) read back by a process with no in-memory state.
  class SharedStoreSubscriptions < GraphQL::Subscriptions
    STORE = {}
    DELIVERIES = Hash.new { |h, k| h[k] = [] }

    def initialize(**options)
      super
      @store = STORE
    end

    def reset
      @store.clear
      DELIVERIES.clear
    end

    def write_subscription(query, events)
      subscription_id = query.context[:subscription_id] ||= build_id
      record = {
        query_string: query.query_string,
        variables: query.provided_variables,
        context: query.context.to_h,
        operation_name: query.operation_name,
      }
      @store[subscription_record_key(subscription_id)] = Serialize.dump(record)
      events.each do |event|
        @store[event_topic_key(event.topic)] ||= {}
        @store[event_topic_key(event.topic)][subscription_id] = event.fingerprint
      end
    end

    def read_subscription(subscription_id)
      raw = @store[subscription_record_key(subscription_id)]
      return nil if raw.nil?
      # A real second process has a live schema/context available for resolving
      # scalar type tags, so pass one through.
      context = GraphQL::Query::NullContext.new(schema: @schema)
      Serialize.load(raw, context)
    end

    def delete_subscription(subscription_id)
      @store.delete(subscription_record_key(subscription_id))
      @store.each do |key, subscribers|
        next unless key.start_with?("topic:")
        subscribers.delete(subscription_id)
        @store.delete(key) if subscribers.empty?
      end
    end

    def execute_all(event, object)
      subscribers = @store[event_topic_key(event.topic)] || {}
      subscribers.each_key do |subscription_id|
        result = execute_update(subscription_id, event, object)
        deliver(subscription_id, result) unless result.nil?
      end
    end

    def deliver(subscription_id, result)
      DELIVERIES[subscription_id] << result
    end

    def deliveries
      DELIVERIES
    end

    # Test helpers for replaying raw records against the store.
    def raw_write_subscription(subscription_id, raw_record, topic)
      @store[subscription_record_key(subscription_id)] = raw_record
      @store[event_topic_key(topic)] ||= {}
      @store[event_topic_key(topic)][subscription_id] = "fingerprint"
    end

    private

    def subscription_record_key(subscription_id)
      "subscription:#{subscription_id}"
    end

    def event_topic_key(topic)
      "topic:#{topic}"
    end
  end

  class PlainStringSubscription < GraphQL::Schema::Subscription
    argument :name, String, required: false
    field :ok, Boolean
  end

  class PlainSubscriptionRoot < GraphQL::Schema::Object
    field :plain, subscription: PlainStringSubscription
  end

  class PlainQueryRoot < GraphQL::Schema::Object
    field :dummy, Integer
  end

  class PlainScalarSchema < GraphQL::Schema
    query(PlainQueryRoot)
    subscription(PlainSubscriptionRoot)
  end

  class SharedStoreSchema < GraphQL::Schema
    query(QueryRoot)
    subscription(SubscriptionRoot)
    use SharedStoreSubscriptions
  end

  let(:schema) { SharedStoreSchema }
  let(:subscriptions) { schema.subscriptions }

  before do
    subscriptions.reset
    RESOLVED_ARGUMENTS.clear
  end

  def subscribe(query_str, variables:)
    schema.execute(query_str, variables: variables, context: { socket: build_socket })
  end

  def build_socket
    "socket-#{SecureRandom.hex(4)}"
  end

  # Re-create the subscriptions manager, dropping all in-memory state while
  # keeping the serialized shared store. This stands in for a second process.
  def reload_subscriptions
    schema.subscriptions = SharedStoreSubscriptions.new(schema: schema)
    schema.subscriptions
  end

  describe "topic generation" do
    let(:field) { schema.subscription.fields["numberedItem"] }
    let(:context) { GraphQL::Query.new(schema, "{ __typename }", validate: false).context }

    it "tags custom scalar values with their GraphQL type" do
      event = GraphQL::Subscriptions::Event.new(
        name: "numberedItem",
        arguments: { "identifier" => IdentifierCode.new(7) },
        field: field,
        context: context,
        scope: nil,
      )
      assert_includes event.topic, IdentifierScalar.graphql_name
      assert_includes event.topic, "007"
    end

    it "builds distinct topics for different scalar types sharing one text" do
      numbered_field = schema.subscription.fields["numberedItem"]
      labelled_field = schema.subscription.fields["labelledItem"]

      numbered_event = GraphQL::Subscriptions::Event.new(
        name: "numberedItem",
        arguments: { "identifier" => IdentifierCode.new(7) },
        field: numbered_field,
        context: context,
        scope: nil,
      )
      labelled_event = GraphQL::Subscriptions::Event.new(
        name: "labelledItem",
        arguments: { "label" => LabelTag.new("007") },
        field: labelled_field,
        context: context,
        scope: nil,
      )

      refute_equal numbered_event.topic, labelled_event.topic
      assert_includes numbered_event.topic, IdentifierScalar.graphql_name
      assert_includes labelled_event.topic, LabelScalar.graphql_name
    end

    it "leaves built-in scalar arguments without a type tag" do
      plain_field = PlainScalarSchema.subscription.fields["plain"]
      plain_context = GraphQL::Query.new(PlainScalarSchema, "{ __typename }", validate: false).context
      event = GraphQL::Subscriptions::Event.new(
        name: "plain",
        arguments: { "name" => "abc" },
        field: plain_field,
        context: plain_context,
        scope: nil,
      )
      refute_includes event.topic, GraphQL::Subscriptions::Serialize::SCALAR_TYPE_KEY
      assert_includes event.topic, "abc"
    end

    it "tags every element of a custom scalar list" do
      event = GraphQL::Subscriptions::Event.new(
        name: "numberedItem",
        arguments: { "codes" => [IdentifierCode.new(7), IdentifierCode.new(8)] },
        field: field,
        context: context,
        scope: nil,
      )
      type_occurrences = event.topic.scan(IdentifierScalar.graphql_name).size
      assert_equal 2, type_occurrences
      assert_includes event.topic, "007"
      assert_includes event.topic, "008"
    end

    it "tags the same scalar alias consistently when it repeats in a nested input" do
      nested_field = schema.subscription.fields["numberedItem"]
      event = GraphQL::Subscriptions::Event.new(
        name: "numberedItem",
        arguments: {
          "identifier" => IdentifierCode.new(7),
          "filter" => { "identifier" => IdentifierCode.new(7) },
        },
        field: nested_field,
        context: context,
        scope: nil,
      )
      # The alias `identifier` appears twice (top level and nested) and both
      # occurrences carry the same scalar type representation.
      assert_equal 2, event.topic.scan(IdentifierScalar.graphql_name).size
      assert_equal 2, event.topic.scan("007").size
    end
  end

  describe "round trip through the shared store" do
    let(:query_str) do
      <<~GRAPHQL
        subscription($identifier: IdentifierScalar, $filter: ScalarFilterInput) {
          numberedItem(identifier: $identifier, filter: $filter) { value }
        }
      GRAPHQL
    end

    let(:labelled_query_str) do
      <<~GRAPHQL
        subscription($label: LabelScalar, $filter: ScalarFilterInput) {
          labelledItem(label: $label, filter: $filter) { value }
        }
      GRAPHQL
    end

    it "only updates the subscription whose scalar type matches the trigger" do
      subscribe(query_str, variables: { "identifier" => "007", "filter" => { "identifier" => "007" } })
      subscribe(labelled_query_str, variables: { "label" => "007", "filter" => { "label" => "007" } })

      reloaded = reload_subscriptions
      # The trigger carries the same text for both kinds of arguments, but only
      # the identifier-typed event may match the identifier subscription.
      reloaded.trigger(
        :numbered_item,
        { "identifier" => "007", "filter" => { "identifier" => "007" } },
        nil,
      )

      assert_equal 1, reloaded.deliveries.values.sum(&:size)
      resolved = RESOLVED_ARGUMENTS.find { |entry| entry[:subscription] == :numbered }
      refute_nil resolved
      assert_equal IdentifierCode, resolved[:identifier_class]
      assert_equal IdentifierCode.new(7), resolved[:identifier]

      # The labelled subscription must not have been hit by the numbered event.
      assert_empty RESOLVED_ARGUMENTS.select { |entry| entry[:subscription] == :labelled }
    end

    it "preserves scalar types for nested input arguments on re-execution" do
      subscribe(query_str, variables: { "filter" => { "identifier" => "007" } })

      reloaded = reload_subscriptions
      reloaded.trigger(
        :numbered_item,
        { "filter" => { "identifier" => "007" } },
        nil,
      )

      assert_equal 1, reloaded.deliveries.values.sum(&:size)
      resolved = RESOLVED_ARGUMENTS.first
      refute_nil resolved
      assert_equal IdentifierCode, resolved[:nested_identifier_class]
      assert_equal IdentifierCode.new(7), resolved[:nested_identifier]
    end
  end

  describe "replaying persisted records in a fresh process" do
    let(:query_str) do
      <<~GRAPHQL
        subscription($identifier: IdentifierScalar) {
          numberedItem(identifier: $identifier) { value }
        }
      GRAPHQL
    end

    # Build the topic a pre-upgrade process would have written: a plain scalar
    # text with no type tag, embedded by the legacy recursive serializer.
    let(:legacy_topic) do
      GraphQL::Subscriptions::Serialize.dump_recursive(
        [nil, "numberedItem", { "identifier" => "007" }],
      )
    end

    # Build the topic a current process writes for the same argument, now
    # carrying the scalar's type tag.
    let(:tagged_topic) do
      marker = GraphQL::Subscriptions::Serialize.encode_scalar(IdentifierScalar.graphql_name, "007")
      GraphQL::Subscriptions::Serialize.dump_recursive(
        [nil, "numberedItem", { "identifier" => marker }],
      )
    end

    it "reads an untagged legacy record through the explicit plain compatibility path" do
      legacy_record = GraphQL::Subscriptions::Serialize.dump(
        query_string: query_str,
        variables: { "identifier" => "007" },
        context: {},
        operation_name: nil,
      )

      reloaded = reload_subscriptions
      reloaded.raw_write_subscription("legacy-sub", legacy_record, legacy_topic)

      # The stored value has no type tag, so it is read verbatim rather than
      # being interpreted (or rejected) as a typed scalar. This is the explicit
      # read rule for records written before type tagging existed.
      loaded = reloaded.read_subscription("legacy-sub")
      assert_equal "007", loaded[:variables]["identifier"]
      assert_equal query_str, loaded[:query_string]

      # By contrast, a current record carrying a type tag resolves the same
      # text back into the scalar's application value.
      tagged_marker = GraphQL::Subscriptions::Serialize.encode_scalar(IdentifierScalar.graphql_name, "007")
      tagged_record = GraphQL::Subscriptions::Serialize.dump(
        query_string: query_str,
        variables: { "identifier" => tagged_marker },
        context: {},
        operation_name: nil,
      )
      reloaded.raw_write_subscription("tagged-sub", tagged_record, tagged_topic)
      tagged_loaded = reloaded.read_subscription("tagged-sub")
      assert_instance_of IdentifierCode, tagged_loaded[:variables]["identifier"]
      assert_equal IdentifierCode.new(7), tagged_loaded[:variables]["identifier"]
    end

    it "raises a descriptive error for an unknown scalar tag instead of mismatching another subscription" do
      unknown_marker = GraphQL::Subscriptions::Serialize.encode_scalar("RemovedScalar", "007")
      unknown_record = GraphQL::Subscriptions::Serialize.dump(
        query_string: query_str,
        variables: { "identifier" => unknown_marker },
        context: {},
        operation_name: nil,
      )

      reloaded = reload_subscriptions
      unknown_topic = GraphQL::Subscriptions::Serialize.dump_recursive(
        [nil, "numberedItem", { "identifier" => unknown_marker }],
      )
      reloaded.raw_write_subscription("unknown-sub", unknown_record, unknown_topic)

      # Register a real, current subscription too, so we can prove the broken
      # record doesn't get conflated with a healthy one.
      subscribe(query_str, variables: { "identifier" => "007" })

      error = assert_raises(GraphQL::Subscriptions::Serialize::UnknownScalarTypeError) do
        # Replay the stale record directly, as a second process would on boot.
        reloaded.read_subscription("unknown-sub")
      end
      assert_includes error.message, "RemovedScalar"

      # The healthy, schema-known subscription remains independently addressable
      # and is never accidentally matched by the unknown record.
      reloaded.trigger(:numbered_item, { "identifier" => "007" }, nil)
      assert_equal 1, reloaded.deliveries.values.sum(&:size)
      assert_equal [IdentifierCode], RESOLVED_ARGUMENTS.map { |entry| entry[:identifier_class] }.uniq
    end

    it "keeps tagged and legacy topics distinct so a record cannot hit the wrong subscriber" do
      refute_equal legacy_topic, tagged_topic
      assert_includes tagged_topic, IdentifierScalar.graphql_name
      refute_includes legacy_topic, GraphQL::Subscriptions::Serialize::SCALAR_TYPE_KEY
    end
  end

  describe "Serialize" do
    let(:context) { GraphQL::Query::NullContext.new(schema: schema) }
    let(:marker) { GraphQL::Subscriptions::Serialize.encode_scalar(IdentifierScalar.graphql_name, "007") }

    it "round-trips a type-tagged scalar and coerces it back to the scalar's value" do
      dumped = GraphQL::Subscriptions::Serialize.dump(marker)
      loaded = GraphQL::Subscriptions::Serialize.load(dumped, context)
      assert_instance_of IdentifierCode, loaded
      assert_equal IdentifierCode.new(7), loaded
    end

    it "keeps type tags atomic inside nested arrays and hashes" do
      nested = { "items" => [marker, { "inner" => marker }] }
      dumped = GraphQL::Subscriptions::Serialize.dump(nested)
      loaded = GraphQL::Subscriptions::Serialize.load(dumped, context)
      expected = IdentifierCode.new(7)
      assert_equal [expected, { "inner" => expected }], loaded["items"]
    end

    it "renders the type and text together in a recursive topic fragment" do
      fragment = GraphQL::Subscriptions::Serialize.dump_recursive(marker)
      assert_equal "#{IdentifierScalar.graphql_name}:007", fragment
    end

    it "reads untagged (legacy) records through the plain compatibility path" do
      legacy_record = GraphQL::Subscriptions::Serialize.dump({ "identifier" => "007" })
      loaded = GraphQL::Subscriptions::Serialize.load(legacy_record, context)
      assert_equal({ "identifier" => "007" }, loaded)
    end

    it "raises a descriptive error for a type tag unknown to the current schema" do
      unknown_marker = GraphQL::Subscriptions::Serialize.encode_scalar("DeprecatedScalar", "007")
      dumped = GraphQL::Subscriptions::Serialize.dump(unknown_marker)
      error = assert_raises(GraphQL::Subscriptions::Serialize::UnknownScalarTypeError) do
        GraphQL::Subscriptions::Serialize.load(dumped, context)
      end
      assert_includes error.message, "DeprecatedScalar"
      assert_includes error.message, "007"
    end

    it "still loads untagged records when no context is available" do
      legacy_record = GraphQL::Subscriptions::Serialize.dump({ "identifier" => "007" })
      loaded = GraphQL::Subscriptions::Serialize.load(legacy_record)
      assert_equal({ "identifier" => "007" }, loaded)
    end
  end
end
