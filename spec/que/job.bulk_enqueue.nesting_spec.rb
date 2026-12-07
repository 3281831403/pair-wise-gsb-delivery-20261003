# frozen_string_literal: true

require 'spec_helper'

describe Que::Job, '.bulk_enqueue nesting' do
  class NestedBulkParentJob < Que::Job; end
  class NestedBulkChildJob < Que::Job; end

  describe "explicit nesting" do
    it "rejects a nested call that does not explicitly opt in" do
      error =
        assert_raises(Que::Error) do
          Que.bulk_enqueue do
            Que.bulk_enqueue { nil }
          end
        end

      assert_match(/nested: true/, error.message)
    end

    it "rejects nested: or participate: when there is no parent scope" do
      assert_raises_with_message(Que::Error, /only make sense/) do
        Que.bulk_enqueue(nested: true) { nil }
      end

      assert_raises_with_message(Que::Error, /only make sense/) do
        Que.bulk_enqueue(participate: true) { nil }
      end
    end

    it "requires a block" do
      assert_raises(Que::Error) { Que.bulk_enqueue }
    end

    it "lets each scope inspect its own planned jobs and options" do
      seen_child = nil

      Que.bulk_enqueue(job_options: { priority: 9 }) do |parent|
        NestedBulkParentJob.enqueue('a')

        seen_child =
          Que.bulk_enqueue(
            nested: true,
            participate: true,
            job_options: { run_at: Time.now + 60 },
          ) do |child|
            NestedBulkParentJob.enqueue('b')
            child
          end

        assert_equal [['a']], parent.jobs.map { |attrs| attrs[:args] }
        assert_equal({ priority: 9 }, parent.job_options)
        assert_equal [['b']], seen_child.jobs.map { |attrs| attrs[:args] }
        assert_in_delta Time.now + 60, seen_child.job_options[:run_at], QueSpec::TIME_SKEW
      end

      assert_match(/\Abulk_enqueue_\d+\z/, seen_child.identifier)
      assert seen_child.succeeded?
      assert seen_child.participating?
    end
  end

  describe "failure isolation" do
    it "keeps the parent going when a participating child fails, and drops only the child's jobs" do
      failed_scope = nil

      results =
        Que.bulk_enqueue do |parent|
          NestedBulkParentJob.enqueue('A')

          begin
            Que.bulk_enqueue(nested: true, participate: true) do |child|
              NestedBulkChildJob.enqueue('B')
              raise "intentional child failure"
            end
          rescue Que::BulkEnqueue::NestedBulkEnqueueFailed => error
            failed_scope = error.bulk_enqueue_scope
          end

          NestedBulkParentJob.enqueue('C')

          Que.bulk_enqueue(nested: true, participate: true) do
            NestedBulkParentJob.enqueue('D')
          end

          assert parent.succeeded?
        end

      assert failed_scope.failed?
      assert_kind_of RuntimeError, failed_scope.error
      assert_equal [['B']], failed_scope.jobs.map { |attrs| attrs[:args] }

      persisted = jobs_dataset.order(:id).map { |row| row[:args] }
      assert_equal [['A'], ['C'], ['D']], persisted

      assert results.all? { |job| job.is_a?(Que::Job) }
      assert_equal 3, results.length
    end

    it "never commits anything if the outer scope itself fails" do
      assert_raises(RuntimeError) do
        Que.bulk_enqueue do
          NestedBulkParentJob.enqueue('outer')

          Que.bulk_enqueue(nested: true, participate: true) do
            NestedBulkParentJob.enqueue('child')
          end

          raise "outer failure"
        end
      end

      assert_equal 0, jobs_dataset.count
    end

    it "does not let a non-participating child leak its preparation into the parent" do
      isolated =
        Que.bulk_enqueue do
          NestedBulkParentJob.enqueue('outer')

          child =
            Que.bulk_enqueue(nested: true) do |scope|
              NestedBulkParentJob.enqueue('isolated')
              scope
            end

          refute child.participating?
        end

      assert_equal [['outer']], jobs_dataset.map { |row| row[:args] }
      assert_equal [['outer']], isolated.map { |job| job.que_attrs[:args] }
    end

    it "rejects participation beneath an ancestor that opted out" do
      error = nil

      Que.bulk_enqueue do
        Que.bulk_enqueue(nested: true) do
          begin
            Que.bulk_enqueue(nested: true, participate: true) { nil }
          rescue Que::Error => caught
            error = caught
          end
        end
      end

      assert_match(/every ancestor scope also participates/, error.message)
    end
  end

  describe "independent write requests" do
    it "keeps jobs with the same queue but different run_at in separate requests" do
      recorder = Que::BulkEnqueue::Recorder.new

      Que.bulk_enqueue(persister: recorder) do
        NestedBulkParentJob.enqueue('immediate')

        Que.bulk_enqueue(
          nested: true,
          participate: true,
          job_options: { run_at: Time.now + 120 },
        ) do
          NestedBulkParentJob.enqueue('scheduled')
        end
      end

      assert_equal 2, recorder.write_requests.length
      assert_equal 2, recorder.transaction_rounds.length

      by_run_at =
        recorder.write_requests.map do |request|
          [request.job_options[:run_at].nil?, request.entries.map { |entry| entry[:args] }]
        end.to_h

      assert_equal [['immediate']], by_run_at[true]
      assert_equal [['scheduled']], by_run_at[false]
    end

    it "preserves true scheduling order when parent and child batches interleave" do
      recorder = Que::BulkEnqueue::Recorder.new

      Que.bulk_enqueue(persister: recorder) do
        NestedBulkParentJob.enqueue('p1')

        Que.bulk_enqueue(nested: true, participate: true, job_options: { queue: 'q' }) do
          NestedBulkParentJob.enqueue('c1')
        end

        NestedBulkParentJob.enqueue('p2')

        Que.bulk_enqueue(nested: true, participate: true, job_options: { queue: 'q' }) do
          NestedBulkParentJob.enqueue('c2')
        end

        NestedBulkParentJob.enqueue('p3')
      end

      ordered_args = recorder.write_requests.flat_map { |request| request.entries.map { |entry| entry[:args] } }
      assert_equal [%w[p1], %w[c1], %w[p2], %w[c2], %w[p3]], ordered_args

      # The two 'q' batches stay separate because default-queue work sits in
      # between them, and each segment maps to its own transaction round.
      queues = recorder.write_requests.map { |request| request.job_options[:queue] }
      assert_equal [nil, 'q', nil, 'q', nil], queues
      assert_equal 5, recorder.transaction_rounds.length
    end

    it "coalesces adjacent jobs that share the same class and options" do
      recorder = Que::BulkEnqueue::Recorder.new

      Que.bulk_enqueue(persister: recorder) do
        NestedBulkParentJob.enqueue('a1')
        NestedBulkParentJob.enqueue('a2')
      end

      assert_equal 1, recorder.write_requests.length
      assert_equal [%w[a1], %w[a2]], recorder.write_requests.first.entries.map { |entry| entry[:args] }
    end

    it "opens one transaction round per write request against a real database" do
      Que.bulk_enqueue do
        NestedBulkParentJob.enqueue('one')

        Que.bulk_enqueue(
          nested: true,
          participate: true,
          job_options: { run_at: Time.now + 30 },
        ) do
          NestedBulkParentJob.enqueue('two')
        end
      end

      assert_equal 2, jobs_dataset.count
      rows = jobs_dataset.order(:id).all
      assert_in_delta Time.now, rows.first[:run_at], QueSpec::TIME_SKEW
      assert_in_delta Time.now + 30, rows.last[:run_at], QueSpec::TIME_SKEW
      assert_equal [['one'], ['two']], rows.map { |row| row[:args] }
    end

    it "still rejects mixed job classes within one scope with the legacy message" do
      error =
        assert_raises(Que::Error) do
          Que.bulk_enqueue do
            NestedBulkParentJob.enqueue
            NestedBulkChildJob.enqueue
          end
        end

      assert_equal "When using .bulk_enqueue, all jobs enqueued must be of the same job class", error.message
    end
  end

  describe "recorder" do
    it "records write requests and transaction rounds without touching the database" do
      recorder = Que::BulkEnqueue::Recorder.new

      jobs =
        Que.bulk_enqueue(persister: recorder) do
          NestedBulkParentJob.enqueue('r1')

          Que.bulk_enqueue(nested: true, participate: true, job_options: { queue: 'other' }) do
            NestedBulkParentJob.enqueue('r2')
          end
        end

      assert_equal 0, jobs_dataset.count
      assert_equal [['r1'], ['r2']], jobs.map { |job| job.que_attrs[:args] }
      assert_equal 2, recorder.write_requests.length
      assert_equal 2, recorder.transaction_rounds.length

      request = recorder.write_requests.last
      assert_equal 'other', request.job_options[:queue]
      assert_equal 'NestedBulkParentJob', request.job_class
    end

    it "is available via the :recorder shorthand and the Que.recorder helper" do
      captured = nil
      Que.bulk_enqueue(persister: :recorder) do |scope|
        NestedBulkParentJob.enqueue
        captured = scope.persister
      end

      assert_kind_of Que::BulkEnqueue::Recorder, captured
      assert_kind_of Que::BulkEnqueue::Recorder, Que.recorder
    end

    it "rejects an unknown persister name with an explicit reason" do
      assert_raises_with_message(Que::Error, /Unknown bulk enqueue persister/) do
        Que.bulk_enqueue(persister: :nope) { nil }
      end
    end
  end
end
