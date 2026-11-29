# frozen_string_literal: true

require "ostruct"

describe Kafka::Pause do
  let(:clock) { OpenStruct.new(now: 30) }
  let(:pause) { Kafka::Pause.new(clock: clock) }

  # A clock that moves forward every single time it is read, which makes any
  # double sampling observable.
  class AdvancingClock
    def initialize(start)
      @now = start
    end

    def now
      @now += 1
    end
  end

  describe "#paused?" do
    it "returns true if we're paused" do
      pause.pause!

      expect(pause.paused?).to eq true
    end

    it "returns false if we're not paused" do
      pause.pause!
      pause.resume!

      expect(pause.paused?).to eq false
    end
  end

  describe "#pause_duration" do
    it "uses the configured clock rather than the system clock" do
      pause.pause!

      clock.now = 42

      expect(pause.pause_duration).to eq 12
    end

    it "returns zero while not paused" do
      expect(pause.pause_duration).to eq 0
    end

    it "returns zero when the clock moves before the start of the pause" do
      pause.pause!

      clock.now = 5

      expect(pause.pause_duration).to eq 0
    end
  end

  describe "#reading" do
    it "reports an idle, manually recoverable state while not paused" do
      reading = pause.reading

      expect(reading.paused?).to eq false
      expect(reading.elapsed_time).to eq 0
      expect(reading.recovered?).to eq false
      expect(reading.ends_at).to be_nil
    end

    it "samples the clock once per observation" do
      advancing = AdvancingClock.new(100)
      advancing_pause = Kafka::Pause.new(clock: advancing)
      # #pause! reads the clock once (100 -> 101 internally), then the reading
      # must read it exactly once more (101 -> 102), so every field is based
      # on the same sample of 101: elapsed 1, deadline 111, not yet recovered.
      advancing_pause.pause!(timeout: 10)

      reading = advancing_pause.reading

      expect(reading.paused?).to eq true
      expect(reading.elapsed_time).to eq 1
      expect(reading.ends_at).to eq 111
      expect(reading.recovered?).to eq false
    end

    it "does not resume an expired pause or consume backoff attempts" do
      pause.pause!(timeout: 10, exponential_backoff: true)
      clock.now = 40

      reading = pause.reading

      expect(reading.paused?).to eq true
      expect(reading.recovered?).to eq true
      expect(pause.paused?).to eq true
      expect(pause.expired?).to eq true

      # A subsequent pause keeps the second backoff attempt rather than
      # restarting the sequence, proving the reading consumed no attempts.
      pause.resume!
      pause.pause!(timeout: 10, exponential_backoff: true)

      expect(pause.reading.ends_at).to eq(clock.now + 20)
    end

    context "with a paused partition and a manually controlled clock" do
      it "describes a full pause lifecycle in a single consistent observation" do
        clock.now = 100
        pause.pause!(timeout: 6, exponential_backoff: true, max_timeout: 10)

        clock.now = 104
        reading = pause.reading
        expect(reading.paused?).to eq true
        expect(reading.elapsed_time).to eq 4
        expect(reading.recovered?).to eq false
        expect(reading.ends_at).to eq 106

        clock.now = 106
        reading = pause.reading
        expect(reading.paused?).to eq true
        expect(reading.elapsed_time).to eq 6
        expect(reading.recovered?).to eq true
        expect(reading.ends_at).to eq 106

        # A clock moved backwards past the start of the pause clamps the
        # elapsed time to zero instead of reporting a negative duration.
        clock.now = 99
        reading = pause.reading
        expect(reading.paused?).to eq true
        expect(reading.elapsed_time).to eq 0
        expect(reading.recovered?).to eq false
        expect(reading.ends_at).to eq 106

        # Resuming clears the deadline and any accumulated duration.
        pause.resume!
        reading = pause.reading
        expect(reading.paused?).to eq false
        expect(reading.elapsed_time).to eq 0
        expect(reading.recovered?).to eq false
        expect(reading.ends_at).to be_nil
      end

      it "keeps a manual recovery deadline absent without a timeout" do
        clock.now = 100
        pause.pause!

        clock.now = 200
        reading = pause.reading

        expect(reading.paused?).to eq true
        expect(reading.elapsed_time).to eq 100
        expect(reading.recovered?).to eq false
        expect(reading.ends_at).to be_nil
      end

      it "tracks exponential backoff across pauses until the backoff is reset" do
        clock.now = 100
        pause.pause!(timeout: 6, exponential_backoff: true, max_timeout: 10)

        pause.resume!

        # The second attempt doubles the timeout to twelve seconds, but the
        # configured maximum caps it at ten.
        clock.now = 200
        pause.pause!(timeout: 6, exponential_backoff: true, max_timeout: 10)
        reading = pause.reading
        expect(reading.ends_at).to eq 210
        expect(reading.paused?).to eq true
        expect(reading.elapsed_time).to eq 0
        expect(reading.recovered?).to eq false

        pause.resume!
        pause.reset!

        # Clearing the backoff restarts the sequence from the base timeout.
        clock.now = 300
        pause.pause!(timeout: 6, exponential_backoff: true, max_timeout: 10)
        expect(pause.reading.ends_at).to eq 306
      end
    end
  end

  describe "#expired?" do
    it "returns false if no timeout was specified" do
      pause.pause!
      expect(pause.expired?).to eq false
    end

    it "returns false if the timeout has not yet passed" do
      pause.pause!(timeout: 10)

      clock.now = 39

      expect(pause.expired?).to eq false
    end

    it "returns true if the timeout has passed" do
      pause.pause!(timeout: 10)

      clock.now = 40

      expect(pause.expired?).to eq true
    end

    context "with exponential backoff" do
      it "doubles the timeout with each attempt" do
        pause.pause!(timeout: 10, exponential_backoff: true)
        pause.resume!
        pause.pause!(timeout: 10, exponential_backoff: true)
        pause.resume!
        pause.pause!(timeout: 10, exponential_backoff: true)

        expect(pause.expired?).to eq false

        clock.now += 10 + 20 + 40

        expect(pause.expired?).to eq true
        expect(pause.expired?).to eq true
      end

      it "never pauses for more than the max timeout" do
        pause.pause!(timeout: 10, max_timeout: 30, exponential_backoff: true)
        pause.resume!
        pause.pause!(timeout: 10, max_timeout: 30, exponential_backoff: true)
        pause.resume!
        pause.pause!(timeout: 10, max_timeout: 30, exponential_backoff: true)

        clock.now += 29

        expect(pause.expired?).to eq false

        clock.now += 1

        expect(pause.expired?).to eq true
      end
    end
  end
end
