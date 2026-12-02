# frozen_string_literal: true

require "yabeda"
require "yabeda/base_adapter"
require "yabeda/test_adapter"

STDOUT.sync = true

$failures = []

def check(description, condition)
  if condition
    puts "  ok: #{description}"
  else
    $failures << description
    puts "FAIL: #{description}"
  end
end

def reset_yabeda
  Yabeda.reset!
  Yabeda.register_adapter(:test, Yabeda::TestAdapter.instance)
end

class RecordingAdapter < Yabeda::BaseAdapter
  attr_reader :events

  def initialize
    super
    @events = []
  end

  def perform_counter_increment!(metric, tags, increment)
    @events << [metric.name, tags.dup, increment]
  end

  def register_counter!(_metric); end
end

puts "== Scenario 1: cap of 2, group default shard=west, increments a,b,c,a =="
reset_yabeda
recorder_one = RecordingAdapter.new
recorder_two = RecordingAdapter.new
Yabeda.register_adapter(:one, recorder_one)
Yabeda.register_adapter(:two, recorder_two)

Yabeda.configure do
  group :shop do
    default_tag :shard, "west"
    counter :purchases, tags: %i[user shard], series_limit: 2
  end
end
Yabeda.configure!
purchases = Yabeda.shop_purchases

result_a = purchases.increment({ user: "a" }, by: 1)
result_b = purchases.increment({ user: "b" }, by: 1)
result_c = purchases.increment({ user: "c" }, by: 1)
result_a_again = purchases.increment({ user: "a" }, by: 1)

west_a = { shard: "west", user: "a" }
west_b = { shard: "west", user: "b" }
west_c = { shard: "west", user: "c" }

check("a accepted twice and accumulates to 2", (result_a == 1) && (result_a_again == 2))
check("b accepted with value 1", result_b == 1)
check("c returns a rejected result", result_c.is_a?(Yabeda::Counter::RejectedIncrement))
check("rejected result is checkable", result_c.rejected? && !result_c.accepted?)
check("rejected result carries final tags and limit", (result_c.tags == west_c) && (result_c.series_limit == 2))
check("local a cumulative value is 2", purchases.get(west_a) == 2)
check("local b cumulative value is 1", purchases.get(west_b) == 1)
check("local c series is invisible", purchases.get(west_c).nil?)
check("only two local series exist", purchases.values.keys.sort_by(&:to_s) == [west_a, west_b].sort_by(&:to_s))

test_counters = Yabeda::TestAdapter.instance.counters[purchases]
check("test adapter knows only a and b", test_counters.keys.sort_by(&:to_s) == [west_a, west_b].sort_by(&:to_s))
check("test adapter has no c series", !test_counters.key?(west_c))
check("test adapter a value is 2", test_counters[west_a] == 2)
check("test adapter b value is 1", test_counters[west_b] == 1)

recorders = [recorder_one, recorder_two]
recorders.each_with_index do |adapter, index|
  tags_seen = adapter.events.map { |_name, tags, _inc| tags }
  distinct = tags_seen.uniq.sort_by(&:to_s)
  check("adapter #{index} sees exactly two distinct tag sets", distinct == [west_a, west_b].sort_by(&:to_s))
  check("adapter #{index} never saw c", tags_seen.none? { |tags| tags == west_c })
  check("adapter #{index} received fully resolved tags", tags_seen.all? { |tags| (tags == west_a) || (tags == west_b) })
  check("adapter #{index} got three increments (a,b,a)", adapter.events.size == 3)
end

puts "== Scenario 2: explicit shard=west in different key order lands on existing b =="
result_b_again = purchases.increment({ shard: "west", user: "b" }, by: 1)
check("different order explicit tags reuse existing b series", result_b_again == 2)
check("still only two series after reuse", purchases.values.size == 2)
check("b cumulative is now 2 locally", purchases.get(west_b) == 2)
check("recorders still know only two series", recorder_one.events.map { |_n, tags, _i| tags }.uniq.size == 2)

puts "== Scenario 3: temporary tags participate in final label resolution and quota =="
reset_yabeda
recorder = RecordingAdapter.new
Yabeda.register_adapter(:one, recorder)
Yabeda.configure do
  group :shop do
    default_tag :shard, "west"
    counter :temp_check, tags: %i[user shard region], series_limit: 1
  end
end
Yabeda.configure!
temp_metric = Yabeda.shop_temp_check
first = Yabeda.with_tags(region: "eu") { temp_metric.increment({ user: "a" }) }
second = Yabeda.with_tags(region: "us") { temp_metric.increment({ user: "a" }) }
same = Yabeda.with_tags(region: "eu") { temp_metric.increment({ user: "a" }, by: 4) }
eu_tags = { shard: "west", region: "eu", user: "a" }
us_tags = { shard: "west", region: "us", user: "a" }
check("first temporary-tag series accepted", first == 1)
check("different temporary-tag combination is a new series and rejected", second.rejected?)
check("rejected temporary series is invisible", temp_metric.get(us_tags).nil?)
check("same temporary combination keeps accumulating", (same == 5) && (temp_metric.get(eu_tags) == 5))

puts "== Scenario 4: metrics without series_limit keep unbounded behavior =="
reset_yabeda
Yabeda.configure do
  group :shop do
    counter :unbounded, tags: %i[user]
  end
end
Yabeda.configure!
unbounded = Yabeda.shop_unbounded
unbounded_results = Array.new(5) { |i| unbounded.increment({ user: "user#{i}" }) }
check("all distinct series accepted without cap", unbounded_results == [1, 1, 1, 1, 1])
check("five series stored", unbounded.values.size == 5)

puts "== Scenario 5: one slot left, two concurrent distinct new combos =="
reset_yabeda
Yabeda.configure do
  group :shop do
    counter :race, tags: %i[user], series_limit: 2
  end
end
Yabeda.configure!
race_metric = Yabeda.shop_race
race_metric.increment({ user: "first" })

barrier_lock = Mutex.new
barrier_cv = ConditionVariable.new
ready = false
outcomes = []
outcomes_lock = Mutex.new
racing_users = %w[second third]
threads = racing_users.map do |user|
  Thread.new do
    barrier_lock.synchronize do
      barrier_cv.wait(barrier_lock) until ready
    end
    result = race_metric.increment({ user: user })
    outcomes_lock.synchronize { outcomes << [user, result] }
  end
end
barrier_lock.synchronize do
  ready = true
  barrier_cv.broadcast
end
threads.each(&:join)

accepted = outcomes.reject { |_user, result| result.respond_to?(:rejected?) && result.rejected? }
rejected = outcomes.select { |_user, result| result.respond_to?(:rejected?) && result.rejected? }
check("exactly one concurrent new combo accepted", accepted.size == 1)
check("exactly one concurrent new combo explicitly rejected", rejected.size == 1)
check("rejected result is a RejectedIncrement", rejected.all? { |_u, result| result.is_a?(Yabeda::Counter::RejectedIncrement) })
check("total series never exceeds the limit of 2", race_metric.values.size == 2)
check("rejected combo is not locally queryable", race_metric.get({ user: rejected.first[0] }).nil?)

if $failures.empty?
  puts "\nALL CHECKS PASSED"
else
  puts "\n#{$failures.size} FAILURE(S):"
  $failures.each { |failure| puts " - #{failure}" }
  exit 1
end

