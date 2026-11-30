# frozen-string-literal: true

require "fileutils"

module Down
  # generic error which is a superclass to all other errors
  class Error < StandardError; end

  # raised when the file is larger than the specified maximum size
  class TooLarge < Error; end

  # raised when the given URL couldn't be parsed
  class InvalidUrl < Error; end

  # raised when the number of redirects was larger than the specified maximum
  class TooManyRedirects < Error; end

  # raised when the requested resource has not been modified
  class NotModified < Error; end

  # raised when response returned 4xx or 5xx response
  class ResponseError < Error
    # The backend-specific response object (e.g. Net::HTTPResponse, HTTP::Response, HTTPX::Response).
    attr_reader :response #: untyped

    #: (String message, ?untyped response) -> void
    def initialize(message, response = nil)
      super(message)
      @response = response
    end
  end

  # raised when response returned 4xx response
  class ClientError < ResponseError; end

  # raised when response returned 404 response
  class NotFound < ClientError; end

  # raised when response returned 5xx response
  class ServerError < ResponseError; end

  # raised when there was an error connecting to the server
  class ConnectionError < Error; end

  # raised when connecting to the server too longer than the specified timeout
  class TimeoutError < ConnectionError; end

  # raised when an SSL error was raised
  class SSLError < Error; end

  # raised when the downloaded tempfile couldn't be moved to the destination
  # (e.g. another process is holding a file at the destination path).
  #
  # The complete downloaded content stays available in the tempfile carried by
  # the error, which has been re-opened for reading. The caller can persist it
  # without downloading the file again, either via #retry or by moving
  # #tempfile themselves. Ownership of the tempfile is transferred to the
  # caller, who is then responsible for releasing it (e.g. with #close!) or for
  # persisting it (e.g. with #retry).
  class DestinationError < Error
    # The Tempfile holding the complete downloaded content, re-opened for
    # reading.
    attr_reader :tempfile #: Tempfile

    # Alias for #tempfile, since it holds the downloaded file content.
    alias downloaded_file tempfile

    # The destination path the tempfile failed to be moved to.
    attr_reader :destination #: String

    # Moves the given tempfile to the destination, closing it first, as Windows
    # requires file descriptors to be closed before files can be moved. If the
    # move fails, the tempfile is re-opened and a Down::DestinationError is
    # raised which carries it, so that the downloaded content stays available
    # to the caller.
    #
    # This is the shared persisting logic used both by the download backends
    # and by DestinationError#retry.
    #: (Tempfile tempfile, String destination) -> nil
    def self.move(tempfile, destination)
      tempfile.close # required for Windows

      begin
        FileUtils.mv tempfile.path.to_s, destination
      rescue SystemCallError, IOError => exception
        begin
          tempfile.open # keep the downloaded content accessible
        rescue SystemCallError, IOError
          # the content is gone (e.g. the tempfile was moved already), so
          # there is nothing to hand over
        end

        raise new(
          "failed to move downloaded file to #{destination}: #{exception.message}",
          tempfile:     tempfile,
          destination:  destination,
          system_error: exception,
        )
      end

      nil
    end

    #: (String message, tempfile: Tempfile, destination: String, ?system_error: Exception?) -> void
    def initialize(message, tempfile:, destination:, system_error: nil)
      super(message)
      @tempfile     = tempfile
      @destination  = destination
      @system_error = system_error
    end

    # The underlying system error (e.g. Errno::EACCES). It also falls back to
    # the exception's #cause, so a DestinationError raised directly from a
    # rescue block still exposes the error that prevented the move.
    #: () -> Exception?
    def system_error
      @system_error || cause
    end

    # Retries moving the downloaded tempfile, by default to the original
    # destination. A different, writable destination can be given as well.
    # Nothing is downloaded again, the already downloaded content is used.
    #
    # If the move fails again, the tempfile is re-opened and a new
    # DestinationError carrying the same downloaded content is raised. If the
    # move succeeds, the tempfile is moved to the destination by the same
    # operation, so releasing the tempfile afterwards won't remove it.
    #: (?String? destination) -> nil
    def retry(destination = nil)
      destination ||= @destination

      DestinationError.move(tempfile, destination)

      @destination = destination

      nil
    end

    # Releases the downloaded tempfile without persisting it. The original
    # destination is left untouched. Aliased as #release.
    #: () -> nil
    def close!
      tempfile.close!
      nil
    end
    alias release close!
  end
end
