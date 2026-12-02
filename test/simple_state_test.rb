# frozen_string_literal: true

require "test_helper"

class TestSimpleEnum < Minitest::Test
  def setup
    @state = ::Semian::ThreadSafe::State.new
  end

  def teardown
    @state.destroy
  end

  module StateTestCases
    def test_start_closed?
      assert_predicate(@state, :closed?)
    end

    def test_open
      @state.open!

      assert_predicate(@state, :open?)
      assert_equal(:open, @state.value)
    end

    def test_close
      @state.close!

      assert_predicate(@state, :closed?)
      assert_equal(:closed, @state.value)
    end

    def test_half_open
      @state.half_open!

      assert_predicate(@state, :half_open?)
      assert_equal(:half_open, @state.value)
    end

    def test_reset
      @state.reset

      assert_predicate(@state, :closed?)
      assert_equal(:closed, @state.value)
    end

    def test_generation_starts_at_zero
      assert_equal(0, @state.generation)
    end

    def test_generation_advances_on_each_real_change
      @state.open!
      assert_equal(1, @state.generation)

      @state.half_open!
      assert_equal(2, @state.generation)

      @state.close!
      assert_equal(3, @state.generation)
    end

    def test_setting_the_same_state_does_not_advance_generation
      @state.open!
      assert_equal(1, @state.generation)

      @state.open!
      assert_equal(1, @state.generation)

      @state.close!
      @state.close!
      assert_equal(2, @state.generation)
    end

    def test_reset_restores_the_initial_generation
      @state.open!
      @state.half_open!

      @state.reset

      assert_predicate(@state, :closed?)
      assert_equal(0, @state.generation)
    end
  end

  include StateTestCases
end
