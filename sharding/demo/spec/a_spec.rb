require_relative 'spec_helper'

RSpec.describe 'Group A' do
  before(:context) do
    ShardObservability.record("A before-context")
  end

  after(:context) do
    ShardObservability.record("A after-context")
  end

  it 'A one', :shardable do
    expect(1 + 1).to eq(2)
  end

  it 'A two', :shardable do
    expect([1, 2]).to contain_exactly(1, 2)
  end
end
