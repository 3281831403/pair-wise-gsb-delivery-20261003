# frozen-string-literal: true

require "down/version"
require "down/chunked_io"
require "down/errors"
require "down/utils"

require "fileutils"

module Down
  class Backend
    # Implemented by each backend.
    # @rbs!
    #   def download: (url, *untyped, **untyped) ?{ (untyped) -> untyped } -> downloaded_file?
    #   def open: (url, *untyped, **untyped) ?{ (untyped) -> untyped } -> ChunkedIO

    #: (url, *untyped, destination: String, **untyped) ?{ (untyped) -> untyped } -> nil
    #: (url, *untyped, **untyped) ?{ (untyped) -> untyped } -> downloaded_file
    def self.download(...)
      new.download(...)
    end

    #: (url, *untyped, **untyped) ?{ (untyped) -> untyped } -> ChunkedIO
    def self.open(...)
      new.open(...)
    end

    private

    # If destination path is defined, move tempfile to the destination,
    # otherwise return the tempfile unchanged.
    #
    # If the move fails, a Down::DestinationError is raised which carries the
    # re-opened tempfile and the destination path, transferring ownership of
    # the tempfile to the caller, so the move can be retried without
    # downloading again. In that case the caller is responsible for releasing
    # the tempfile (with #close!) or persisting it (with #retry).
    #: (Tempfile tempfile, String? destination) -> Tempfile?
    def download_result(tempfile, destination)
      return tempfile unless destination

      DestinationError.move(tempfile, destination)

      nil
    end

    #: [V] (Enumerable[[String, V]] response_headers) -> Hash[String, V]
    def normalize_headers(response_headers)
      response_headers.to_h do |downcased_name, value|
        name = downcased_name.split("-").map(&:capitalize).join("-")
        [name, value]
      end
    end
  end
end
