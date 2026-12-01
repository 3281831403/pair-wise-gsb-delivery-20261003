require_relative 'spec_helper'

RSpec.describe 'Group C' do
  it 'C single', :shardable do
    expect(4 - 1).to eq(3)
  end
end
