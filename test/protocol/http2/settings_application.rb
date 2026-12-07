# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2026, by Samuel Williams.

require "protocol/http2/connection"
require "protocol/http2/stream"
require "stringio"

describe Protocol::HTTP2::Connection do
	# A single in-memory connection. Frames written through the connection land in
	# the StringIO and can be read back, so the acknowledgement decision is observed
	# without sending anything over a real network or injecting special frames.
	let(:io) {StringIO.new(String.new.b)}
	let(:framer) {Protocol::HTTP2::Framer.new(io)}
	let(:connection) {subject.new(framer, 1).tap(&:open!)}

	let(:initial_window_size_setting) {Protocol::HTTP2::Settings::INITIAL_WINDOW_SIZE}
	let(:default_capacity) {Protocol::HTTP2::Window::DEFAULT_CAPACITY}

	def add_stream(id)
		stream = Protocol::HTTP2::Stream.new(connection, id)
		stream.open!
		connection.streams[id] = stream

		return stream
	end

	def settings_frame(capacity)
		frame = Protocol::HTTP2::SettingsFrame.new
		frame.pack([[initial_window_size_setting, capacity]])

		return frame
	end

	# Read every frame currently buffered in the connection's own IO.
	def written_frames
		io.rewind

		frames = []

		until io.eof?
			frames << framer.read_frame
		end

		return frames
	ensure
		io.rewind
		io.truncate(0)
	end

	with "#process_settings" do
		with "a remote SETTINGS_INITIAL_WINDOW_SIZE change" do
			it "adjusts a healthy stream by the difference without resetting used quota" do
				stream = add_stream(1)

				# Consume some quota on the sending window so the window is not pristine:
				stream.remote_window.consume(100)

				connection.process_settings(settings_frame(1000))

				# The setting is committed:
				expect(connection.remote_settings.initial_window_size).to be == 1000

				# The window moves by the difference, and the used quota is preserved:
				expect(stream.remote_window.capacity).to be == 1000
				expect(stream.remote_window.used).to be == 100
				expect(stream.remote_window.available).to be == (1000 - 100)
			end

			it "applies the same difference to every healthy stream" do
				first = add_stream(1)
				second = add_stream(3)

				connection.process_settings(settings_frame(1000))

				[first, second].each do |stream|
					expect(stream.remote_window.capacity).to be == 1000
					expect(stream.remote_window.available).to be == 1000
					expect(stream.remote_window.used).to be == 0
				end

				# Each healthy stream can still be looked up by its own identity only:
				expect(connection.streams.keys).to be == [1, 3]
				expect(connection[1]).to be_equal(first)
				expect(connection[3]).to be_equal(second)
			end

			it "acknowledges the frame only after every stream was applied" do
				add_stream(1)

				connection.process_settings(settings_frame(1000))

				frames = written_frames
				expect(frames.size).to be == 1
				expect(frames.first).to be_a(Protocol::HTTP2::SettingsFrame)
				expect(frames.first).to be(:acknowledgement?)
			end

			it "still acknowledges when there are no active streams" do
				connection.process_settings(settings_frame(1000))

				expect(connection.remote_settings.initial_window_size).to be == 1000

				frames = written_frames
				expect(frames.size).to be == 1
				expect(frames.first).to be(:acknowledgement?)
			end

			with "an acknowledged local SETTINGS_INITIAL_WINDOW_SIZE change" do
				it "adjusts the local windows by the difference without resetting used quota" do
					stream = add_stream(1)

					# Queue a local settings change, as sending a SETTINGS frame does:
					connection.local_settings.append([[initial_window_size_setting, 1000]])

					# The stream's receiving window has some quota already in use:
					stream.local_window.consume(100)

					acknowledgement = Protocol::HTTP2::SettingsFrame.new
					acknowledgement.acknowledgement!

					connection.process_settings(acknowledgement)

					# The local stream window moved by the difference and keeps its quota:
					expect(stream.local_window.capacity).to be == 1000
					expect(stream.local_window.used).to be == 100
					expect(stream.local_window.available).to be == (1000 - 100)

					# The connection receiving window tracks the new desired capacity:
					expect(connection.local_window.desired).to be == 1000
				end
			end
		end

		with "an active stream that rejects the new window size" do
			let(:refusal) {Protocol::HTTP2::FlowControlError.new("Local resource rejected the window update!")}

			it "surfaces a genuine window overflow without acknowledging or committing" do
				healthy = add_stream(1)
				overflowing = add_stream(3)

				# Drive the second stream's window to the maximum allowed size through a
				# normal window update, so a later increase of the initial window size
				# pushes it past the limit. This exercises the real Window logic, not a
				# mock, and sends nothing special over the network.
				overflowing.remote_window.expand(
					Protocol::HTTP2::MAXIMUM_ALLOWED_WINDOW_SIZE - overflowing.remote_window.available
				)

				error = nil

				begin
					# The window is already at the maximum available size, so raising the
					# initial window size to the maximum adds a positive difference that
					# pushes it past the limit:
					connection.process_settings(settings_frame(Protocol::HTTP2::MAXIMUM_ALLOWED_WINDOW_SIZE))
				rescue Protocol::HTTP2::SettingsApplicationError => exception
					error = exception
				end

				expect(error).to be_a(Protocol::HTTP2::SettingsApplicationError)
				expect(error.cause).to be_a(Protocol::HTTP2::FlowControlError)
				expect(error.failed).to be_equal(overflowing)

				# The first stream was applied before the second one overflowed:
				expect(error.applied).to be == [healthy]
				expect(healthy.remote_window.capacity).to be == Protocol::HTTP2::MAXIMUM_ALLOWED_WINDOW_SIZE

				# The overflowing stream keeps its previous capacity...
				expect(overflowing.remote_window.capacity).to be == default_capacity

				# ...the settings are not committed and no acknowledgement is sent:
				expect(connection.remote_settings.initial_window_size).to be == default_capacity
				expect(written_frames).to be(:empty?)
			end

			it "does not confirm the mixed result and records the affected streams" do
				first = add_stream(1)
				second = add_stream(3)

				# Inject the refusal entirely locally: the second in-use stream's window
				# rejects the new capacity. No special frame is put on the wire.
				expect(second.remote_window).to receive(:capacity=) {|value|
					expect(value).to be == 1000
					raise refusal
				}

				error = nil

				begin
					connection.process_settings(settings_frame(1000))
				rescue Protocol::HTTP2::SettingsApplicationError => exception
					error = exception
				end

				# A real failure is raised rather than a success being confirmed:
				expect(error).to be_a(Protocol::HTTP2::SettingsApplicationError)

				# The refusal source is distinguishable from the acknowledgement
				# decision and points at the local resource that rejected:
				expect(error).to be_a(Protocol::HTTP2::FlowControlError)
				expect(error.cause).to be_equal(refusal)
				expect(error.failed).to be_equal(second)

				# The first stream really was applied and remains auditable:
				expect(error.applied).to be == [first]
				expect(first.remote_window.capacity).to be == 1000

				# The refusing stream keeps its old quota:
				expect(second.remote_window.capacity).to be == default_capacity

				# The settings were not committed...
				expect(connection.remote_settings.initial_window_size).to be == default_capacity

				# ...and no acknowledgement frame was written:
				expect(written_frames).to be(:empty?)
			end

			it "does not count a stream which was already closed" do
				first = add_stream(1)
				closed = add_stream(3)

				# The unrelated stream ends before the settings arrive. It leaves the
				# active collection, so it cannot be part of the application outcome:
				closed.close!
				expect(connection.streams).not.to have_keys(3)

				connection.process_settings(settings_frame(1000))

				expect(connection.streams.keys).to be == [1]
				expect(first.remote_window.capacity).to be == 1000
				expect(connection.remote_settings.initial_window_size).to be == 1000

				# The healthy sample can look up only its own state:
				expect(connection[1]).to be_equal(first)
				expect(connection[3]).to be_nil

				frames = written_frames
				expect(frames.size).to be == 1
				expect(frames.first).to be(:acknowledgement?)
			end
		end
	end
end
