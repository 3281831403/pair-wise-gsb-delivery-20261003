# frozen_string_literal: true

RSpec.describe Dry::System::Provider do
  subject(:provider) {
    described_class.new(
      name: :directory,
      target_container: target_container,
      source_class: source_class
    )
  }

  let(:target_container) {
    container = Dry::Core::Container.new

    # Providers expect their target container to expose `registered?`, as
    # Dry::System::Container does.
    def container.registered?(key)
      key?(key)
    end

    container
  }

  let(:source_class) do
    described_class::Source.for(name: :directory) do
      start do
        register(:connection, Object.new)
      end

      stop do
        # no-op
      end
    end
  end

  describe "#acquire / #release" do
    let(:holder_a) { Object.new }
    let(:holder_b) { Object.new }

    it "counts each distinct holder once" do
      provider.acquire(holder_a)
      provider.acquire(holder_a)
      provider.acquire(holder_b)

      expect(provider.reference_count).to eq(2)
    end

    it "stops only when the final holder is released" do
      provider.start
      provider.acquire(holder_a)
      provider.acquire(holder_b)

      provider.release(holder_a)

      expect(provider).to be_started
      expect(provider.reference_count).to eq(1)

      provider.release(holder_b)

      expect(provider).to be_stopped
      expect(provider.reference_count).to eq(0)
    end

    it "ignores a release from a holder that never acquired the provider" do
      provider.start
      provider.acquire(holder_a)

      provider.release(holder_b)

      expect(provider).to be_started
      expect(provider.reference_count).to eq(1)
    end
  end

  describe "restarting after stop" do
    it "runs the lifecycle steps again and registers a fresh component" do
      provider.start
      original = target_container[:connection]

      provider.stop

      expect(provider).to be_stopped
      expect(target_container.key?(:connection)).to be(false)

      provider.start

      expect(provider).to be_started
      expect(target_container[:connection]).not_to be(original)
    end
  end
end
