class FakeUDPSocket
  def initialize(copy_message: false)
    @buffer = []
    @error_on_send = nil
    @error_on_telemetry = nil
    @copy_message = copy_message
  end

  def send(message, *_)
    raise @error_on_send if @error_on_send
    raise @error_on_telemetry if @error_on_telemetry && telemetry_payload?(message)
    message = message.dup if @copy_message

    @buffer.push [message]
  end

  def recv
    @buffer.shift
  end

  def to_s
    inspect
  end

  def inspect
    "<FakeUDPSocket: #{@buffer.inspect}>"
  end

  def error_on_send(err)
    @error_on_send = err
  end

  # Rejects only payloads that carry client telemetry, leaving business
  # metrics accepted. Useful to reproduce an endpoint that refuses telemetry
  # while still ingesting regular metrics.
  def error_on_telemetry(err)
    @error_on_telemetry = err
  end

  def connect(*args)
  end

  def close
  end

  private

  def telemetry_payload?(message)
    message.include?('datadog.dogstatsd.client.')
  end
end