# Public: A class that contains and provides information for the puppet-lint
# checks.
#
# This class should not be used directly, but instead should be inherited.
#
# Examples
#
#   class PuppetLint::Plugin::CheckFoo < PuppetLint::CheckPlugin
#   end
class PuppetLint::CheckPlugin
  # Internal: Initialise a new PuppetLint::CheckPlugin.
  #
  # data - The PuppetLint::Data instance the check should read from. When
  #        nil, the data for the manifest currently being checked is used.
  def initialize(data = nil)
    @problems = []
    @data = data || PuppetLint::Data.current
  end

  # Internal: Check the manifest for problems and filter out any problems that
  # should be ignored.
  #
  # Returns an Array of problem Hashes.
  def run
    check

    @problems.each do |problem|
      next if problem[:check] == :syntax
      next unless @data.ignore_overrides[problem[:check]].key?(problem[:line])

      problem[:kind] = :ignored
      problem[:reason] = @data.ignore_overrides[problem[:check]][problem[:line]]
    end

    @problems
  end

  # Internal: Fix any problems the check plugin has detected.
  #
  # Returns an Array of problem Hashes.
  def fix_problems
    @problems.reject { |problem| problem[:kind] == :ignored || problem[:check] == :syntax }.each do |problem|
      next unless respond_to?(:fix)

      begin
        fix(problem)
        problem[:kind] = :fixed
      rescue PuppetLint::NoFix
        # noop
      end
    end

    @problems
  end

  private

  # Public: Provides the tokenised manifest to the check plugins.
  #
  # Returns an Array of PuppetLint::Lexer::Token objects.
  def tokens
    # When called from a plugins `check` method, the tokens array returned should be a (shallow) copy
    called_from_check = (caller_locations(1..1).first.base_label == 'check')
    @data.tokens(duplicate: called_from_check)
  end

  def add_token(index, token)
    @data.insert(index, token)
  end

  def remove_token(token)
    @data.delete(token)
  end

  # Public: Provides the resource titles to the check plugins.
  #
  # Returns an Array of PuppetLint::Lexer::Token objects.
  def title_tokens
    @data.title_tokens
  end

  # Public: Provides positional information for any resource declarations in
  # the tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def resource_indexes
    @data.resource_indexes
  end

  # Public: Provides positional information for any class definitions in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def class_indexes
    @data.class_indexes
  end

  # Public: Provides positional information for any defined type definitions in
  # the tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def defined_type_indexes
    @data.defined_type_indexes
  end

  # Public: Provides positional information for any node definitions in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def node_indexes
    @data.node_indexes
  end

  # Public: Provides positional information for any array definitions in the
  # tokens array to the check plugins.
  #
  # Returns an array of hashes containing the position information.
  def array_indexes
    @data.array_indexes
  end

  # Public: Provides positional information for any hash definitions in the
  # tokens array to the check plugins.
  #
  # Returns an array of hashes containing the position information.
  def hash_indexes
    @data.hash_indexes
  end

  # Public: Provides positional information for any default definitions in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def defaults_indexes
    @data.defaults_indexes
  end

  # Public: Provides positional information for any function definition in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def function_indexes
    @data.function_indexes
  end

  # Public: Provides the expanded path of the file being analysed to check
  # plugins.
  #
  # Returns the String path.
  def fullpath
    @data.fullpath
  end

  # Public: Provides the path of the file being analysed as it was provided to
  # puppet-lint to the check plugins.
  #
  # Returns the String path.
  def path
    @data.path
  end

  # Public: Provides the name of the file being analysed to the check plugins.
  #
  # Returns the String file name.
  def filename
    @data.filename
  end

  # Public: Provides a list of formatting tokens to the check plugins.
  #
  # Returns an Array of Symbol token types.
  def formatting_tokens
    @data.formatting_tokens
  end

  # Public: Provides a list of manifest lines to the check plugins.
  #
  # Returns an Array of manifest lines.
  def manifest_lines
    @data.manifest_lines
  end

  # Internal: Prepare default problem report information.
  #
  # Returns a Hash of default problem information.
  def default_info
    @default_info ||= {
      check: self.class.const_get(:NAME),
      fullpath:,
      path:,
      filename:
    }
  end

  # Public: Report a problem with the manifest being checked.
  #
  # kind    - The Symbol problem type (:warning or :error).
  # problem - A Hash containing the attributes of the problem
  #   :message      - The String message describing the problem.
  #   :line         - The Integer line number of the location of the problem.
  #   :column       - The Integer column number of the location of the problem.
  #   :check        - The Symbol name of the check that detected the problem.
  #   :description  - The description of the check that detected the problem.
  #   :help_uri     - The help web page of the check that detected the problem.
  #
  # Returns nothing.
  def notify(kind, problem)
    problem[:kind] = kind
    problem.merge!(default_info) { |_key, v1, _v2| v1 }

    raise ArgumentError, 'unknown value passed for kind' unless [:warning, :error, :fixed].include?(kind)

    [:message, :line, :column, :check].each do |attr|
      raise ArgumentError, "problem hash must contain #{attr.inspect}" unless problem.key?(attr)
    end

    @problems << problem
  end
end
