# frozen_string_literal: true

require "protocol/http2/frame_registry"

module FrameRegistryFixtures
	class FirstFrame < Protocol::HTTP2::Frame
		TYPE = 0x20
	end
	
	class SecondFrame < Protocol::HTTP2::Frame
		TYPE = 0x20
	end
	
	class OtherFirstFrame < Protocol::HTTP2::Frame
		TYPE = 0x21
	end
	
	class NotAFrame
	end
end

describe Protocol::HTTP2::FrameRegistry do
	let(:registry) {subject.new}
	
	with "#publish" do
		it "publishes a new generation atomically" do
			snapshot = registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::FirstFrame)
			
			expect(snapshot.generation).to be == 1
			expect(snapshot.extensions).to be == {FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::FirstFrame}
			expect(snapshot.frames[FrameRegistryFixtures::FirstFrame::TYPE]).to be == FrameRegistryFixtures::FirstFrame
		end
		
		it "does not replace protocol frame definitions" do
			snapshot = registry.publish(0 => FrameRegistryFixtures::NotAFrame)
			
			expect(snapshot.frames[0]).to be == Protocol::HTTP2::DataFrame
			expect(snapshot.extensions).to be(:empty?)
		end
		
		it "leaves the previous generation active after a failed update" do
			registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::FirstFrame)
			generation = registry.generation
			
			expect do
				registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => Object.new)
			end.to raise_exception(ArgumentError)
			
			expect(registry.generation).to be == generation
			expect(registry.last_update).to be(:failed?)
			expect(registry.extensions[FrameRegistryFixtures::FirstFrame::TYPE]).to be == FrameRegistryFixtures::FirstFrame
		end
		
		it "removes an extension when its entry is nil" do
			registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::FirstFrame)
			
			snapshot = registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => nil)
			
			expect(snapshot.extensions).to be(:empty?)
			expect(snapshot.resolve(FrameRegistryFixtures::FirstFrame::TYPE)).to be == Protocol::HTTP2::Frame
		end
		
		it "leaves the previous generation active after a cancelled update" do
			registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::FirstFrame)
			generation = registry.generation
			
			snapshot = registry.publish do
				throw :cancel
			end
			
			expect(snapshot.generation).to be == generation
			expect(registry.last_update).to be(:cancelled?)
			expect(registry.extensions[FrameRegistryFixtures::FirstFrame::TYPE]).to be == FrameRegistryFixtures::FirstFrame
		end
	end
	
	with "#snapshot" do
		it "keeps a captured snapshot stable across publication" do
			registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::FirstFrame)
			snapshot = registry.snapshot
			
			registry.publish(FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::SecondFrame)
			
			expect(snapshot.generation).to be == 1
			expect(snapshot.resolve(FrameRegistryFixtures::FirstFrame::TYPE)).to be == FrameRegistryFixtures::FirstFrame
			expect(registry.snapshot.generation).to be == 2
			expect(registry.snapshot.resolve(FrameRegistryFixtures::FirstFrame::TYPE)).to be == FrameRegistryFixtures::SecondFrame
		end
	end
	
	with "private registries" do
		it "does not share generations between instances" do
			first = subject.new
			second = subject.new
			
			first.publish(FrameRegistryFixtures::FirstFrame::TYPE => FrameRegistryFixtures::FirstFrame)
			
			expect(first.registry_id).to be == first.registry_id
			expect(second.registry_id).to be == second.registry_id
			expect(first.registry_id).not.to be == second.registry_id
			expect(first.generation).to be == 1
			expect(second.generation).to be == 0
		end
	end
end
