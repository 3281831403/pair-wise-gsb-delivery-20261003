module Dotenv
  # A `.env` file that will be read and parsed into a Hash
  class Environment < Hash
    attr_reader :filename, :overwrite

    # Create a new Environment
    #
    # @param filename [String] the path to the file to read
    # @param overwrite [Boolean] whether the parser should assume existing values will be overwritten
    # @param inherited [Hash, nil] values visible to this file before it is parsed
    def initialize(filename, overwrite: false, inherited: nil)
      super()
      @filename = filename
      @overwrite = overwrite
      @inherited = inherited
      load
    end

    def load
      update Parser.call(read, overwrite: overwrite, inherited: inherited)
    end

    def read
      File.open(@filename, "rb:bom|utf-8", &:read)
    end

    private

    attr_reader :inherited
  end
end
