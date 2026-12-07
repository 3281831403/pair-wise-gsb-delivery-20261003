require 'set'
require 'puppet-lint/lexer'

class PuppetLint
  # Public: Build a cross-file report describing how class and defined type
  # references resolve across one or more declared search roots.
  #
  # The resolver only performs static analysis. It never evaluates Puppet
  # manifests and does not load Puppet itself. When a reference uses a dynamic
  # name (for example a variable or a string built at runtime), the reference
  # is reported as unresolved instead of being guessed.
  #
  # Each manifest is interpreted relative to the single search root it actually
  # belongs to, so two roots may define identically named classes without one
  # shadowing or being confused with the other.
  class ClassIndex
    # Token types that introduce a class or defined type definition. The
    # following NAME token holds the name of the definition.
    DEFINITION_TYPES = %i[CLASS DEFINE].freeze

    # Keyword tokens whose following NAME token is a class reference rather
    # than a definition (include-like declaration functions).
    DECLARATION_KEYWORDS = %w[include require contain].freeze

    # Token types that may hold a fully qualified class name.
    NAME_TOKENS = %i[NAME FUNCTION_NAME].freeze

    # Internal: Pair a parsed manifest with the search root it belongs to.
    class Manifest
      # Public: Returns the String path of the manifest file.
      attr_reader :path

      # Public: Returns the String search root the manifest belongs to.
      attr_reader :root

      # Public: Returns an Array of PuppetLint::Lexer::Token objects.
      attr_reader :tokens

      # Public: Initialise a parsed manifest.
      #
      # path   - The String path of the manifest file.
      # root   - The String search root the manifest belongs to.
      # tokens - An Array of PuppetLint::Lexer::Token objects.
      def initialize(path, root, tokens)
        @path = path
        @root = root
        @tokens = tokens
      end
    end

    # Internal: A single class or defined type definition discovered in a
    # manifest.
    class Definition
      attr_accessor :name, :path, :root, :line, :column, :keyword

      def initialize(name:, path:, root:, line:, column:, keyword:)
        @name = name
        @path = path
        @root = root
        @line = line
        @column = column
        @keyword = keyword
      end
    end

    # Internal: A single class reference discovered in a manifest.
    class Reference
      attr_accessor :name, :path, :root, :line, :column, :dynamic, :keyword

      def initialize(name:, path:, root:, line:, column:, keyword:, dynamic: false)
        @name = name
        @path = path
        @root = root
        @line = line
        @column = column
        @keyword = keyword
        @dynamic = dynamic
      end
    end

    # Public: Build a cross-file resolution report.
    #
    # manifests - An Array of Hashes, each describing one manifest to analyse:
    #             :root - The String search root the manifest belongs to.
    #             :path - The String path of the manifest file.
    #             :code - The String manifest contents.
    # roots     - An optional Array of String search roots that were declared.
    #             Roots that no manifest could be read from are still reported
    #             as unavailable. Defaults to the distinct roots seen in the
    #             manifests.
    #
    # Returns a Hash with:
    #   :roots       - An Array of Hashes describing each declared root.
    #   :definitions - A Hash keyed by class name with every candidate found.
    #   :references  - An Array of Hashes, one per static or dynamic reference.
    def self.resolve(manifests, roots: nil)
      new(manifests, roots).report
    end

    # Public: Read manifests from disk and build a cross-file resolution
    # report. Roots that cannot be read do not abort the run; the definitions
    # that were confirmed from the readable roots are still delivered.
    #
    # files - An Array of Hashes, each describing one manifest on disk:
    #         :root - The String search root the manifest belongs to.
    #         :path - The String path of the manifest file.
    # roots - An optional Array of declared String search roots.
    #
    # Returns the report Hash described in .resolve.
    def self.resolve_files(files, roots: nil)
      manifests = []
      read_errors = {}

      files.each do |entry|
        root = entry[:root]
        path = entry[:path]

        if File.readable?(path)
          manifests << entry.merge(code: File.read(path))
        else
          read_errors[root] = "unable to read #{path}"
        end
      end

      index = new(manifests, roots)
      read_errors.each { |root, message| index.mark_root_unavailable(root, message) }
      index.report
    end

    # Public: Initialise a resolver.
    def initialize(manifests, declared_roots = nil)
      @manifests = []
      @root_errors = {}

      @declared_roots =
        if declared_roots.nil?
          manifests.map { |entry| entry[:root] }.uniq
        else
          declared_roots.dup
        end

      manifests.each { |entry| parse(entry) }
    end

    # Internal: Record a search root whose manifests could not be read. A later
    # retry replaces this state instead of being masked by the earlier failure.
    def mark_root_unavailable(root, message)
      @root_errors[root] = message
    end

    # Public: Compute the resolution report.
    #
    # Returns the report Hash described in .resolve.
    def report
      definitions = collect_definitions
      references = collect_references
      sorted_definitions = sort_definitions(definitions)

      {
        roots: root_report,
        definitions: definition_report(sorted_definitions),
        references: reference_report(sort_references(references), sorted_definitions)
      }
    end

    private

    # Internal: Tokenise one manifest and remember it together with its root.
    # Lexer failures are treated like an unreadable root rather than aborting
    # the whole report.
    def parse(entry)
      root = entry[:root]
      path = entry[:path]
      tokens = PuppetLint::Lexer.new.tokenise(entry[:code].to_s)
      @manifests << Manifest.new(path, root, tokens)
    rescue PuppetLint::LexerError => e
      @root_errors[root] = "unable to parse #{path}: #{e.message}"
    end

    # Internal: Describe every declared search root, including roots that could
    # not be read, so callers know what is missing.
    def root_report
      seen_roots = @manifests.map(&:root).to_set

      @declared_roots.sort_by(&:to_s).map do |root|
        available = seen_roots.include?(root)
        entry = { root: root, available: available }
        entry[:error] = @root_errors[root] if !available && @root_errors.key?(root)
        entry
      end
    end

    # Internal: Gather every definition grouped by name. Ordering is based on
    # the manifest and token order so it does not depend on hash traversal.
    def collect_definitions
      definitions = Hash.new { |hash, key| hash[key] = [] }

      each_code_token do |manifest, token, index, tokens|
        next unless DEFINITION_TYPES.include?(token.type)

        name_token = tokens[index + 1..].find do |candidate|
          !%i[WHITESPACE NEWLINE INDENT].include?(candidate.type)
        end
        next if name_token.nil? || !NAME_TOKENS.include?(name_token.type)

        definitions[name_token.value] << Definition.new(
          name: name_token.value,
          path: manifest.path,
          root: manifest.root,
          line: name_token.line,
          column: name_token.column,
          keyword: token.value
        )
      end

      definitions
    end

    # Internal: Gather every class reference, keeping dynamic names separate.
    def collect_references
      references = []

      each_code_token do |manifest, token, index, tokens|
        next unless token.type == :NAME && DECLARATION_KEYWORDS.include?(token.value)

        operand = tokens[index + 1..].find { |candidate| !formatting?(candidate) }
        next if operand.nil?

        if operand.type == :VARIABLE
          references << Reference.new(
            name: nil,
            path: manifest.path,
            root: manifest.root,
            line: operand.line,
            column: operand.column,
            dynamic: true,
            keyword: token.value
          )
          next
        end

        next unless NAME_TOKENS.include?(operand.type)

        references << Reference.new(
          name: operand.value,
          path: manifest.path,
          root: manifest.root,
          line: operand.line,
          column: operand.column,
          dynamic: false,
          keyword: token.value
        )
      end

      references
    end

    # Internal: Turn definitions into the public, order independent report
    # structure. Candidates are limited to the root of each referencing manifest
    # at resolution time; here every discovered candidate is exposed.
    def definition_report(definitions)
      definitions.each_with_object({}) do |(name, candidates), result|
        result[name] = candidates.map do |definition|
          {
            name: definition.name,
            root: definition.root,
            path: definition.path,
            relative_path: strip_root(definition.path, definition.root),
            line: definition.line,
            column: definition.column,
            keyword: definition.keyword
          }
        end
      end
    end

    # Internal: Resolve each reference against definitions from the same root
    # only. Dynamic references and missing files are reported but never guessed.
    def reference_report(references, definitions)
      references.map do |reference|
        entry = {
          path: reference.path,
          root: reference.root,
          line: reference.line,
          column: reference.column,
          keyword: reference.keyword,
          dynamic: reference.dynamic
        }

        if reference.dynamic
          entry[:name] = nil
          entry[:status] = :dynamic
          entry[:candidates] = []
          entry[:message] = 'class name is computed at runtime and cannot be resolved statically'
          next entry
        end

        entry[:name] = reference.name
        candidates = sort_candidate_list(candidates_for(reference, definitions))
        entry[:candidates] = candidates

        if candidates.empty?
          entry[:status] = :unresolved
          entry[:resolved] = nil
          entry[:message] = missing_message(reference)
        else
          entry[:status] = candidates.length > 1 ? :ambiguous : :resolved
          entry[:resolved] = candidates.first
        end

        entry
      end
    end

    # Internal: Select definitions whose name matches and which live in the same
    # search root as the referencing manifest.
    def candidates_for(reference, definitions)
      (definitions[reference.name] || [])
        .select { |definition| definition.root == reference.root }
        .map do |definition|
          {
            name: definition.name,
            root: definition.root,
            path: definition.path,
            relative_path: strip_root(definition.path, definition.root),
            line: definition.line,
            column: definition.column,
            keyword: definition.keyword
          }
        end
    end

    # Internal: Explain what could not be verified when a reference does not
    # resolve, distinguishing an unavailable root from a missing definition.
    def missing_message(reference)
      if @root_errors.key?(reference.root)
        "search root #{reference.root.inspect} could not be read: #{@root_errors[reference.root]}"
      elsif !@declared_roots.include?(reference.root)
        "search root #{reference.root.inspect} was not declared"
      else
        "no definition of #{reference.name} found in search root #{reference.root.inspect}"
      end
    end

    # Internal: Yield each non formatting token together with its manifest and
    # index. Iteration follows the supplied manifest order and is independent of
    # any Hash traversal order.
    def each_code_token
      @manifests.each do |manifest|
        tokens = manifest.tokens
        tokens.each_with_index do |token, index|
          next if formatting?(token)

          yield(manifest, token, index, tokens)
        end
      end
    end

    def formatting?(token)
      PuppetLint::Lexer::FORMATTING_TOKENS.include?(token.type)
    end

    # Internal: Return a new definitions Hash whose names and candidates are in
    # a deterministic order so traversal order cannot change the report.
    def sort_definitions(definitions)
      definitions.keys.sort.each_with_object({}) do |name, sorted|
        sorted[name] = sort_definition_list(definitions[name])
      end
    end

    def sort_references(references)
      references.sort_by { |reference| identity_key(reference) }
    end

    def sort_definition_list(definitions)
      definitions.sort_by { |definition| location_key(definition) }
    end

    def sort_candidate_list(candidates)
      candidates.sort_by { |candidate| [candidate[:path], candidate[:line], candidate[:column]] }
    end

    def identity_key(record)
      [
        record.respond_to?(:name) ? record.name.to_s : '',
        record.root.to_s,
        record.path.to_s,
        record.line.to_i,
        record.column.to_i
      ]
    end

    def location_key(record)
      [record.root.to_s, record.path.to_s, record.line.to_i, record.column.to_i]
    end

    def strip_root(path, root)
      return path if root.nil? || root.to_s.empty?

      suffix = path
      if path.start_with?(root.to_s)
        suffix = path[root.to_s.length..]
      end
      suffix = suffix.sub(%r{\A[\/\\]+}, '')
      suffix.tr(File::ALT_SEPARATOR.to_s, File::SEPARATOR)
    end
  end
end
