require_relative 'spec_helper'

RSpec.describe 'Group B' do
  it 'B single', :shardable do
    expect('b'.upcase).to eq('B')
  end

  # Deliberately untagged: under a `-t shardable` run this example is filtered
  # out while the rest of group B remains, letting the drift check demonstrate
  # example-level (not just whole-group) candidate differences.
  it 'B auxiliary' do
    expect(:b.to_s).to eq('b')
  end
end
