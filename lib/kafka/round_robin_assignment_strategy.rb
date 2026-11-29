module Kafka

  # A round robin assignment strategy inpired on the
  # original java client round robin assignor. It's capable
  # of handling identical as well as different topic subscriptions
  # accross the same consumer group.
  #
  # The result only depends on stable values -- sorted member ids, sorted
  # topic names and numeric partition ids -- so reordering the group
  # metadata cannot change who owns which partition.
  #
  # When a previous assignment is supplied the strategy first minimises the
  # load of the busiest member within the subscription constraints, and then
  # keeps as many still valid previous assignments as possible without going
  # over that limit. Previous entries that are stale (unknown member, topic
  # no longer subscribed, partition no longer present) are ignored so they can
  # never block a reassignment.
  class RoundRobinAssignmentStrategy
    # @param previous_assignment [Hash, nil] optional default previous
    #   assignment; it can be overridden per call.
    def initialize(previous_assignment: nil)
      @previous_assignment = previous_assignment
    end

    def protocol_name
      "roundrobin"
    end

    # Assign the topic partitions to the group members.
    #
    # @param cluster [Kafka::Cluster]
    # @param members [Hash<String, Kafka::Protocol::JoinGroupResponse::Metadata>] a hash
    #   mapping member ids to metadata
    # @param partitions [Array<Kafka::ConsumerGroup::Assignor::Partition>] a list of
    #   partitions the consumer group processes
    # @param previous_assignment [Hash, nil] the assignment produced by the
    #   previous generation. Accepts the return shape of this method, a
    #   Kafka::Protocol::MemberAssignment, or a hash of topic => partition ids.
    # @return [Hash<String, Array<Kafka::ConsumerGroup::Assignor::Partition>] a hash
    #   mapping member ids to partitions.
    def call(cluster:, members:, partitions:, previous_assignment: nil)
      previous = previous_assignment.nil? ? @previous_assignment : previous_assignment

      member_ids = members.keys.sort_by(&:to_s)
      partitions_by_topic = group_partitions_by_topic(members, partitions)

      return {} if member_ids.empty? || partitions_by_topic.empty?

      retained = retained_assignments(previous, members, partitions_by_topic)

      if previous.nil?
        # Nothing to preserve: use the classic round robin walk, which is the
        # historical behaviour of this strategy.
        round_robin_assignment(member_ids, partitions_by_topic, members)
      else
        # A previous assignment was supplied, even if none of it is still
        # valid. Aim for the smallest possible max load and retain whatever
        # remains applicable.
        sticky_assignment(member_ids, members, partitions_by_topic, retained)
      end
    end

    # Partitions relevant to the group, ordered by topic and numeric
    # partition id.
    def valid_sorted_partitions(members, partitions)
      subscribed_topics = members.each_value.flat_map { |metadata| topics_of(metadata) }.uniq

      partitions
        .select { |partition| subscribed_topics.include?(partition.topic.to_s) }
        .uniq { |partition| partition_key(partition) }
        .sort_by { |partition| partition_sort_key(partition) }
    end

    private

    # { topic => [partition, ...] } for subscribed topics, each list sorted by
    # numeric partition id.
    def group_partitions_by_topic(members, partitions)
      grouped = {}

      valid_sorted_partitions(members, partitions).each do |partition|
        (grouped[partition.topic.to_s] ||= []) << partition
      end

      grouped
    end

    # Classic round robin over the globally sorted partitions. Used when there
    # is nothing to preserve.
    def round_robin_assignment(member_ids, partitions_by_topic, members)
      assignments = {}
      index = 0
      size = member_ids.size

      partitions_by_topic.keys.sort.each do |topic|
        partitions_by_topic[topic].each do |partition|
          size.times do |offset|
            member_id = member_ids[(index + offset) % size]
            next unless subscribed_to?(members[member_id], topic)

            (assignments[member_id] ||= []) << partition
            index = (index + offset + 1) % size
            break
          end
        end
      end

      assignments
    end

    # Keeps the previous assignment for as many partitions as possible while
    # never exceeding the smallest achievable maximum member load.
    def sticky_assignment(member_ids, members, partitions_by_topic, retained)
      max_load = minimal_max_load(member_ids, members, partitions_by_topic)

      totals, kepts = allocate_topic_counts(
        member_ids: member_ids,
        members: members,
        partitions_by_topic: partitions_by_topic,
        retained: retained,
        max_load: max_load,
      )

      build_assignment(member_ids, partitions_by_topic, totals, kepts, retained)
    end

    # { member_id => { topic => [partition_id, ...] } } for the previous
    # assignments that are still valid. Duplicate or stale entries are
    # dropped so they cannot block a reassignment.
    def retained_assignments(previous_assignment, members, partitions_by_topic)
      retained = {}
      claimed = {}

      previous_claims(previous_assignment)
        .sort_by { |member_id, topic, partition_id| [member_id.to_s, topic.to_s, partition_id.to_i] }
        .each do |member_id, topic, partition_id|
          topic = topic.to_s
          partition_id = partition_id.to_i

          next unless members.key?(member_id)
          next unless subscribed_to?(members[member_id], topic)

          topic_partitions = partitions_by_topic[topic]
          next if topic_partitions.nil?

          known_ids = topic_partitions.map { |partition| partition.partition_id.to_i }
          next unless known_ids.include?(partition_id)

          claim_key = [topic, partition_id]
          next if claimed.key?(claim_key)

          claimed[claim_key] = true
          member_retained = (retained[member_id] ||= {})
          (member_retained[topic] ||= []) << partition_id
        end

      retained.each_value do |member_retained|
        member_retained.each_value(&:sort!)
      end

      retained
    end

    # Smallest maximum member load that still allows every partition to be
    # assigned inside the subscription constraints.
    def minimal_max_load(member_ids, members, partitions_by_topic)
      partition_count = partitions_by_topic.values.sum(&:size)
      upper_bound = partition_count
      lower_bound = (partition_count.to_f / member_ids.size).ceil

      partitions_by_topic.each do |topic, topic_partitions|
        subscribers = member_ids.count { |member_id| subscribed_to?(members[member_id], topic) }
        next if subscribers.zero?

        lower_bound = [
          lower_bound,
          (topic_partitions.size.to_f / subscribers).ceil,
        ].max
      end

      while lower_bound < upper_bound
        middle = (lower_bound + upper_bound) / 2

        if load_feasible?(member_ids, members, partitions_by_topic, middle)
          upper_bound = middle
        else
          lower_bound = middle + 1
        end
      end

      lower_bound
    end

    # True when every partition can be assigned without any member holding
    # more than `max_load` partitions.
    def load_feasible?(member_ids, members, partitions_by_topic, max_load)
      network, source, sink, = build_network(
        member_ids: member_ids,
        members: members,
        partitions_by_topic: partitions_by_topic,
        max_load: max_load,
        retained: {},
      )

      network.max_flow(source, sink) == partitions_by_topic.values.sum(&:size)
    end

    # Chooses how many partitions of each topic every member gets. Partitions
    # inside a topic are interchangeable, so a compact member/topic flow is
    # enough: retained partitions carry a cost of -1, which makes the
    # min cost max flow keep as many old assignments as the load cap allows.
    def allocate_topic_counts(member_ids:, members:, partitions_by_topic:, retained:, max_load:)
      network, source, sink, topic_edges = build_network(
        member_ids: member_ids,
        members: members,
        partitions_by_topic: partitions_by_topic,
        max_load: max_load,
        retained: retained,
      )

      network.min_cost_max_flow(source, sink)

      totals = {}
      kepts = {}

      topic_edges.each do |(member_id, topic), edges|
        total = edges[:keep] ? network.flow(edges[:keep]) : 0
        total += network.flow(edges[:free])
        next if total.zero?

        (totals[member_id] ||= {})[topic] = total
        (kepts[member_id] ||= {})[topic] = edges[:keep] ? network.flow(edges[:keep]) : 0
      end

      [totals, kepts]
    end

    def build_network(member_ids:, members:, partitions_by_topic:, max_load:, retained:)
      topics = partitions_by_topic.keys.sort
      member_count = member_ids.size

      member_nodes = {}
      member_ids.each_with_index { |member_id, index| member_nodes[member_id] = index }

      topic_nodes = {}
      topics.each_with_index { |topic, index| topic_nodes[topic] = member_count + index }

      source = member_count + topics.size
      sink = source + 1
      network = FlowNetwork.new(sink + 1)

      member_ids.each do |member_id|
        network.add_edge(source, member_nodes[member_id], max_load, 0)
      end

      topic_edges = {}

      member_ids.each do |member_id|
        topics.each do |topic|
          next unless subscribed_to?(members[member_id], topic)

          keepable = [Array(retained.dig(member_id, topic)).size, partitions_by_topic[topic].size].min
          edges = {
            keep: keepable > 0 ? network.add_edge(
              member_nodes[member_id],
              topic_nodes[topic],
              keepable,
              -1,
            ) : nil,
            free: network.add_edge(
              member_nodes[member_id],
              topic_nodes[topic],
              partitions_by_topic[topic].size,
              0,
            ),
          }

          topic_edges[[member_id, topic]] = edges
        end
      end

      topics.each do |topic|
        network.add_edge(topic_nodes[topic], sink, partitions_by_topic[topic].size, 0)
      end

      [network, source, sink, topic_edges]
    end

    def build_assignment(member_ids, partitions_by_topic, totals, kepts, retained)
      assignments = {}

      partitions_by_topic.keys.sort.each do |topic|
        topic_partitions = partitions_by_topic[topic]
        by_id = {}
        topic_partitions.each { |partition| by_id[partition.partition_id.to_i] = partition }

        used = {}
        capacity_left = {}

        member_ids.each do |member_id|
          total = totals.dig(member_id, topic) || 0
          next if total.zero?

          (assignments[member_id] ||= [])

          keep = [kepts.dig(member_id, topic) || 0, total].min
          kept_ids = Array(retained.dig(member_id, topic)).first(keep)
          assigned = 0

          kept_ids.each do |partition_id|
            partition = by_id[partition_id]
            next if partition.nil? || used.key?(partition_id)

            assignments[member_id] << partition
            used[partition_id] = true
            assigned += 1
          end

          capacity_left[member_id] = total - assigned
        end

        remaining = topic_partitions.reject { |partition| used.key?(partition.partition_id.to_i) }
        distribute_round_robin(member_ids, remaining, capacity_left, assignments)
      end

      assignments.each_value { |assigned| assigned.sort_by! { |partition| partition_sort_key(partition) } }

      assignments
    end

    def distribute_round_robin(member_ids, remaining, capacity_left, assignments)
      return if remaining.empty?

      total_capacity = capacity_left.values.sum
      if total_capacity < remaining.size
        raise "round robin assignment would leave #{remaining.size - total_capacity} partitions unassigned"
      end

      eligible = member_ids.select { |member_id| capacity_left[member_id].to_i > 0 }
      return if eligible.empty?

      pointer = 0

      remaining.each do |partition|
        member_id = nil

        eligible.size.times do
          candidate = eligible[pointer % eligible.size]
          pointer += 1
          next unless capacity_left[candidate].to_i > 0

          member_id = candidate
          break
        end

        (assignments[member_id] ||= []) << partition
        capacity_left[member_id] -= 1
      end
    end

    # Flattens a previous assignment into [member_id, topic, partition_id]
    # triples, accepting the different shapes a caller may pass.
    def previous_claims(previous_assignment)
      return [] if previous_assignment.nil?

      claims = []

      entries =
        if previous_assignment.is_a?(Hash)
          previous_assignment.to_a
        else
          Array(previous_assignment)
        end

      entries.each do |entry|
        next unless entry.is_a?(Array) && entry.size >= 2

        member_id, assigned_partitions = entry
        each_assigned_partition(assigned_partitions) do |topic, partition_id|
          claims << [member_id, topic, partition_id]
        end
      end

      claims
    end

    def each_assigned_partition(assigned_partitions, &block)
      return if assigned_partitions.nil?

      if assigned_partitions.is_a?(Hash)
        assigned_partitions.each do |topic, partition_ids|
          each_partition_id(topic, partition_ids, &block)
        end
      elsif !assigned_partitions.is_a?(Array) && assigned_partitions.respond_to?(:topics)
        assigned_partitions.topics.each do |topic, partition_ids|
          each_partition_id(topic, partition_ids, &block)
        end
      else
        Array(assigned_partitions).each do |entry|
          if entry.respond_to?(:topic) && entry.respond_to?(:partition_id)
            yield entry.topic, entry.partition_id
          elsif entry.is_a?(Array) && entry.size == 2
            each_partition_id(entry[0], entry[1], &block)
          end
        end
      end
    end

    def each_partition_id(topic, partition_ids)
      if partition_ids.is_a?(Array)
        partition_ids.each do |partition_id|
          yield topic, (partition_id.respond_to?(:partition_id) ? partition_id.partition_id : partition_id)
        end
      elsif partition_ids.respond_to?(:partition_id)
        yield topic, partition_ids.partition_id
      elsif !partition_ids.nil?
        yield topic, partition_ids
      end
    end

    def topics_of(metadata)
      return [] if metadata.nil?

      Array(metadata.topics).map(&:to_s)
    end

    def subscribed_to?(metadata, topic)
      topics_of(metadata).include?(topic.to_s)
    end

    def partition_key(partition)
      [partition.topic.to_s, partition.partition_id.to_i]
    end

    def partition_sort_key(partition)
      [partition.topic.to_s, partition.partition_id.to_i, partition.partition_id.to_s]
    end

    # A small flow network used both for the max flow feasibility check and
    # for the min cost flow that preserves previous assignments.
    class FlowNetwork
      def initialize(size)
        @graph = Array.new(size) { [] }
        @edges = []
      end

      # Adds an edge and returns its index. Edges are stored as
      # [to, reverse_index, remaining_capacity, cost, initial_capacity].
      def add_edge(from, to, capacity, cost = 0)
        index = @edges.size

        @edges << [to, index + 1, capacity, cost, capacity]
        @edges << [from, index, 0, -cost, 0]

        @graph[from] << index
        @graph[to] << index + 1

        index
      end

      def flow(edge_index)
        edge = @edges[edge_index]
        edge[4] - edge[2]
      end

      def max_flow(source, sink)
        total_flow = 0

        loop do
          levels = level_graph(source)
          break if levels[sink] < 0

          next_edges = Array.new(@graph.size, 0)

          loop do
            pushed = push_flow(source, sink, Float::INFINITY, levels, next_edges)
            break if pushed <= 0

            total_flow += pushed
          end
        end

        total_flow
      end

      def min_cost_max_flow(source, sink)
        total_flow = 0

        loop do
          distances = Array.new(@graph.size)
          previous_edges = Array.new(@graph.size)
          in_queue = Array.new(@graph.size, false)
          queue = [source]
          head = 0

          distances[source] = 0
          in_queue[source] = true

          while head < queue.size
            node = queue[head]
            head += 1
            in_queue[node] = false

            @graph[node].each do |edge_index|
              edge = @edges[edge_index]
              next if edge[2] <= 0

              candidate = distances[node] + edge[3]

              if distances[edge[0]].nil? || candidate < distances[edge[0]]
                distances[edge[0]] = candidate
                previous_edges[edge[0]] = edge_index

                unless in_queue[edge[0]]
                  in_queue[edge[0]] = true
                  queue << edge[0]
                end
              end
            end
          end

          break if distances[sink].nil?

          amount = Float::INFINITY
          node = sink

          while node != source
            edge = @edges[previous_edges[node]]
            amount = edge[2] if edge[2] < amount
            node = @edges[edge[1]][0]
          end

          node = sink

          while node != source
            edge = @edges[previous_edges[node]]
            edge[2] -= amount
            @edges[edge[1]][2] += amount
            node = @edges[edge[1]][0]
          end

          total_flow += amount
        end

        total_flow
      end

      private

      def level_graph(source)
        levels = Array.new(@graph.size, -1)
        levels[source] = 0
        queue = [source]
        head = 0

        while head < queue.size
          node = queue[head]
          head += 1

          @graph[node].each do |edge_index|
            edge = @edges[edge_index]
            next if edge[2] <= 0 || levels[edge[0]] >= 0

            levels[edge[0]] = levels[node] + 1
            queue << edge[0]
          end
        end

        levels
      end

      def push_flow(node, sink, limit, levels, next_edges)
        return limit if node == sink

        while next_edges[node] < @graph[node].size
          edge_index = @graph[node][next_edges[node]]
          edge = @edges[edge_index]

          if edge[2] > 0 && levels[edge[0]] == levels[node] + 1
            pushed = push_flow(edge[0], sink, [limit, edge[2]].min, levels, next_edges)

            if pushed > 0
              edge[2] -= pushed
              @edges[edge[1]][2] += pushed
              return pushed
            end
          end

          next_edges[node] += 1
        end

        0
      end
    end
  end
end
