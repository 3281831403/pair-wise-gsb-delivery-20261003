# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2023-2024, by Samuel Williams.

require "protocol/http2/framer"

module FramerFixtures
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
	
	# A StringIO which invokes a callback after the frame header has been returned.
	class SwitchAfterHeader < StringIO
		def initialize(data, callback)
			super(data)
			@callback = callback
			@called = false
		end
		
		def read(length = nil, *arguments)
			result = super
			
			if length == 9 and !@called
				@called = true
				@callback.call
			end
			
			return result
		end
	end
end

describe Protocol::HTTP2::Framer do
	let(:stream) {StringIO.new}
	let(:framer) {subject.new(stream)}
	
	with "#flush" do
		it "flushes the underlying stream" do
			expect(stream).to receive(:flush)
			framer.flush
		end
	end
	
	with "#closed?" do
		it "reports the status of the underlying stream" do
			expect(stream).to receive(:closed?).and_return(true)
			expect(framer).to be(:closed?)
		end
	end
	
	with "#read_connection_preface" do
		with "invalid preface" do
			let(:stream) {StringIO.new("Hello World!")}
			
			it "fails with a handshake error" do
				expect{framer.read_connection_preface}.to raise_exception(Protocol::HTTP2::HandshakeError)
			end
		end
		
		with "valid preface" do
			let(:stream) {StringIO.new(Protocol::HTTP2::CONNECTION_PREFACE)}
			
			it "reads the connection preface" do
				expect(framer.read_connection_preface).to be == Protocol::HTTP2::CONNECTION_PREFACE
			end
		end
	end
	
	with "#read_frame" do
		with "invalid frame" do
			let(:stream) {StringIO.new("!")}
			
			it "fails with a end-of-file error" do
				expect{framer.read_frame}.to raise_exception(EOFError)
			end
		end
		
		with "extension decoders" do
			def packed(*frames)
				buffer = StringIO.new
				frames.each{|frame| frame.write(buffer)}
				
				return buffer.string.freeze
			end
			
			let(:data) do
				first = FramerFixtures::FirstFrame.new(0, 0, FramerFixtures::FirstFrame::TYPE, 1)
				first.pack("1")
				second = FramerFixtures::SecondFrame.new(0, 0, FramerFixtures::SecondFrame::TYPE, 1)
				second.pack("2")
				
				packed(first, second)
			end
			
			it "binds the extension table to the complete frame read" do
				framer = subject.new(StringIO.new(data), extensions: {
					FramerFixtures::FirstFrame::TYPE => FramerFixtures::FirstFrame,
				})
				
				stream = FramerFixtures::SwitchAfterHeader.new(data, proc do
					framer.update_extensions(FramerFixtures::FirstFrame::TYPE => FramerFixtures::SecondFrame)
				end)
				framer = subject.new(stream, extensions: {
					FramerFixtures::FirstFrame::TYPE => FramerFixtures::FirstFrame,
				})
				
				first = framer.read_frame
				second = framer.read_frame
				
				expect(first).to be_a(FramerFixtures::FirstFrame)
				expect(first.parse_generation).to be == 0
				expect(first.snapshot).to be == framer.diagnostics[0].snapshot
				
				expect(second).to be_a(FramerFixtures::SecondFrame)
				expect(second.parse_generation).to be == 1
				
				expect(framer.diagnostics[0].type).to be == FramerFixtures::FirstFrame::TYPE
				expect(framer.diagnostics[0].parser).to be == FramerFixtures::FirstFrame
				expect(framer.diagnostics[0].generation).to be == 0
				expect(framer.diagnostics[1].parser).to be == FramerFixtures::SecondFrame
				expect(framer.diagnostics[1].generation).to be == 1
			end
			
			it "uses the generic frame for an unregistered extension" do
				frame = FramerFixtures::OtherFirstFrame.new(0, 0, FramerFixtures::OtherFirstFrame::TYPE, 1)
				frame.pack("1")
				
				framer = subject.new(StringIO.new(packed(frame)), extensions: {
					FramerFixtures::FirstFrame::TYPE => FramerFixtures::FirstFrame,
				})
				
				result = framer.read_frame
				
				expect(result).to be_a(Protocol::HTTP2::Frame)
				expect(result.parser).to be == Protocol::HTTP2::Frame
				expect(result).not.to be(:extension?)
				expect(framer.last_read.type).to be == FramerFixtures::OtherFirstFrame::TYPE
				expect(framer.last_read.parser).to be == Protocol::HTTP2::Frame
			end
			
			it "keeps an already decoded generic frame re-inspectable" do
				first = FramerFixtures::FirstFrame.new(0, 0, FramerFixtures::FirstFrame::TYPE, 1)
				first.pack("1")
				second = FramerFixtures::FirstFrame.new(0, 0, FramerFixtures::FirstFrame::TYPE, 1)
				second.pack("2")
				
				framer = subject.new(StringIO.new(packed(first, second)))
				generic = framer.read_frame
				
				framer.update_extensions(FramerFixtures::FirstFrame::TYPE => FramerFixtures::FirstFrame)
				extension = framer.read_frame
				
				expect(generic).to be_a(Protocol::HTTP2::Frame)
				expect(generic.parser).to be == Protocol::HTTP2::Frame
				expect(generic.parse_version).to be == 0
				expect(generic).not.to be(:extension?)
				
				expect(extension).to be_a(FramerFixtures::FirstFrame)
				expect(extension.parse_version).to be == 1
			end
			
			it "does not replace default protocol frames" do
				frame = Protocol::HTTP2::DataFrame.new
				frame.pack("")
				
				framer = subject.new(StringIO.new(packed(frame)), extensions: {
					0 => FramerFixtures::NotAFrame,
				})
				
				result = framer.read_frame
				
				expect(result).to be_a(Protocol::HTTP2::DataFrame)
				expect(result.parser).to be == Protocol::HTTP2::DataFrame
				expect(framer.last_read.generation).to be == framer.generation
			end
			
			it "uses the original decoder after a failed update" do
				frame = FramerFixtures::FirstFrame.new(0, 0, FramerFixtures::FirstFrame::TYPE, 1)
				frame.pack("1")
				
				framer = subject.new(StringIO.new(packed(frame)), extensions: {
					FramerFixtures::FirstFrame::TYPE => FramerFixtures::FirstFrame,
				})
				generation = framer.generation
				
				expect do
					framer.update_extensions(FramerFixtures::FirstFrame::TYPE => Object.new)
				end.to raise_exception(ArgumentError)
				
				expect(framer.generation).to be == generation
				expect(framer.last_update).to be(:failed?)
				expect(framer.read_frame).to be_a(FramerFixtures::FirstFrame)
			end
			
			it "uses the original decoder after a cancelled update" do
				frame = FramerFixtures::FirstFrame.new(0, 0, FramerFixtures::FirstFrame::TYPE, 1)
				frame.pack("1")
				
				framer = subject.new(StringIO.new(packed(frame)), extensions: {
					FramerFixtures::FirstFrame::TYPE => FramerFixtures::FirstFrame,
				})
				generation = framer.generation
				
				framer.update_extensions do
					throw :cancel
				end
				
				expect(framer.generation).to be == generation
				expect(framer.last_update).to be(:cancelled?)
				expect(framer.read_frame).to be_a(FramerFixtures::FirstFrame)
			end
			
			it "keeps the default entry available during an update" do
				settings = Protocol::HTTP2::SettingsFrame.new
				settings.pack([])
				extension = FramerFixtures::FirstFrame.new(0, 0, FramerFixtures::FirstFrame::TYPE, 1)
				extension.pack("1")
				
				framer = subject.new(StringIO.new(packed(settings, extension)))
				generation = framer.generation
				
				expect do
					framer.update_extensions(FramerFixtures::FirstFrame::TYPE => Object.new)
				end.to raise_exception(ArgumentError)
				
				expect(framer.generation).to be == generation
				expect(framer.read_frame).to be_a(Protocol::HTTP2::SettingsFrame)
			end
			
			it "keeps generations private to each framer" do
				first_extension = FramerFixtures::FirstFrame.new(0, 0, FramerFixtures::FirstFrame::TYPE, 1)
				first_extension.pack("1")
				second_extension = FramerFixtures::SecondFrame.new(0, 0, FramerFixtures::SecondFrame::TYPE, 1)
				second_extension.pack("2")
				
				first_framer = subject.new(StringIO.new(packed(first_extension)), extensions: {
					FramerFixtures::FirstFrame::TYPE => FramerFixtures::FirstFrame,
				})
				second_framer = subject.new(StringIO.new(packed(second_extension)), extensions: {
					FramerFixtures::FirstFrame::TYPE => FramerFixtures::SecondFrame,
				})
				
				expect(first_framer.registry_id).not.to be == second_framer.registry_id
				expect(first_framer.read_frame).to be_a(FramerFixtures::FirstFrame)
				expect(second_framer.read_frame).to be_a(FramerFixtures::SecondFrame)
				expect(first_framer.last_read.generation).to be == 0
				expect(second_framer.last_read.generation).to be == 0
				expect(first_framer.last_read.registry_id).not.to be == second_framer.last_read.registry_id
			end
		end
	end
end
