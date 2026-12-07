# Public: A class that contains and provides information for the puppet-lint
# checks.
#
# This class should not be used directly, but instead should be inherited.
#
# Examples
#
#   class PuppetLint::Plugin::CheckFoo < PuppetLint::CheckPlugin
#   end

# Internal: A unit of work that lets a check plugin commit or roll back the
# changes it made while fixing one problem.
#
# A transaction snapshots the manifest immediately before the fix starts. This
# means a rollback restores only the changes made by this fix; fixes committed
# earlier remain in place.
class PuppetLint::FixTransaction
  # Public: The state of the transaction.
  #
  # One of :pending, :committed, :rolled_back, or :failed.
  attr_reader :status

  # Public: Initialise a transaction for the current manifest.
  def initialize(data = PuppetLint::Data)
    @data = data
    @snapshot = data.snapshot
    @status = :pending
  end

  # Public: Keep the changes made since the transaction started.
  #
  # Returns true if the transaction was committed.
  def commit
    return false unless @status == :pending

    @data.recalculate_positions!
    @status = :committed
    true
  end

  # Public: Discard the changes made since the transaction started.
  #
  # Returns true if the transaction was rolled back.
  def rollback
    return false unless @status == :pending

    @data.restore(@snapshot)
    @status = :rolled_back
    true
  rescue StandardError
    @status = :failed
    false
  end
end

class PuppetLint::CheckPlugin
  # Internal: Initialise a new PuppetLint::CheckPlugin.
  def initialize
    @problems = []
    @problem_targets = {}
  end

  # Internal: Check the manifest for problems and filter out any problems that
  # should be ignored.
  #
  # Returns an Array of problem Hashes.
  def run
    check

    @problems.each do |problem|
      next if problem[:check] == :syntax

      overrides = PuppetLint::Data.ignore_overrides[problem[:check]] ||= {}
      next unless overrides.key?(problem[:line])

      problem[:kind] = :ignored
      problem[:reason] = overrides[problem[:line]]
    end

    @problems
  end

  # Internal: Fix any problems the check plugin has detected.
  #
  # Returns an Array of problem Hashes.
  def fix_problems
    @problems.reject { |problem| problem[:kind] == :ignored || problem[:check] == :syntax }.each do |problem|
      fix_problem(problem)
    end

    @problems
  end

  # Public: Fix a single problem and record whether it was committed, declined,
  # or could not be reconciled with the manifest that is currently being
  # delivered.
  #
  # Returns the problem Hash.
  def fix_problem(problem)
    return problem unless respond_to?(:fix)
    return problem if problem[:kind] == :ignored || problem[:check] == :syntax

    working_problem = relocatable_problem(problem)
    if working_problem.nil?
      problem[:fix_status] = :conflict
      problem[:fix_error] = 'the problem location is no longer present'
      problem[:fix_actual] = actual_manifest_line(problem[:line])
      return problem
    end

    if fix_target_changed?(problem)
      problem[:fix_status] = :conflict
      problem[:fix_error] = 'the problem location was changed by an earlier fix'
      problem[:fix_actual] = actual_manifest_line(working_problem[:line])
      return problem
    end

    transaction = PuppetLint::FixTransaction.new

    begin
      fix(working_problem)
    rescue PuppetLint::NoFix
      restored = transaction.rollback
      problem[:fix_status] = restored ? :not_fixed : :failed
      problem[:fix_error] = restored ? 'NoFix' : 'NoFix (rollback failed)'
      problem[:fix_actual] = actual_manifest_line(problem[:line])
    rescue StandardError => e
      restored = transaction.rollback
      problem[:fix_status] = :failed
      problem[:fix_error] = "#{e.class}: #{e.message}"
      problem[:fix_error] += ' (rollback failed)' unless restored
      problem[:fix_actual] = actual_manifest_line(problem[:line])
    else
      transaction.commit
      problem[:kind] = :fixed
      problem[:fix_status] = :fixed
    end

    problem
  end

  # Internal: Return a copy of a problem whose line and column still point at
  # the token in the manifest that is about to be fixed.
  #
  # A plugin may have committed earlier fixes before this problem is attempted.
  # Those fixes can move the replacement token even though the token object
  # itself is still valid. Problems whose token has disappeared cannot be
  # safely repaired, so nil is returned and the caller records the conflict.
  #
  # Returns a problem Hash or nil.
  def relocatable_problem(problem)
    token = primary_token(problem)
    return problem.dup if token.nil?
    return nil unless tokens.include?(token)

    relocated = problem.dup
    relocated[:line] = token.line
    relocated[:column] = token.column
    relocated
  end

  # Internal: Find the token a problem is anchored to.
  #
  # Returns a PuppetLint::Lexer::Token or nil.
  def primary_token(problem)
    return problem[:token] if problem.key?(:token) && problem[:token]
    return problem[:start_token] if problem.key?(:start_token) && problem[:start_token]
    return problem[:value_token] if problem.key?(:value_token) && problem[:value_token]
    return problem[:var_token] if problem.key?(:var_token) && problem[:var_token]
    return problem[:param_token] if problem.key?(:param_token) && problem[:param_token]

    resource = problem[:resource]
    return nil unless resource.is_a?(Hash)

    params = resource[:param_tokens]
    return nil unless params.is_a?(Array)

    params.first
  end

  # Internal: Determine whether the token a problem refers to still has the
  # content it had when the problem was reported.
  #
  # Returns true when an earlier fix changed the token at the same location,
  # false otherwise.
  def fix_target_changed?(problem)
    expected = @problem_targets[problem.object_id]
    return false if expected.nil?

    token = primary_token(problem)
    return false if token.nil?

    token.type != expected[:type] || token.value != expected[:value]
  end

  # Internal: Capture the token a problem refers to so later fixes can detect
  # a conflicting change at that location.
  #
  # Returns a Hash or nil.
  def target_identity(problem)
    token = primary_token(problem)
    return nil if token.nil?

    {
      type: token.type,
      value: token.value.is_a?(String) ? token.value.dup : token.value,
    }
  end

  # Internal: Render the current line a problem refers to.
  #
  # Returns a String or nil.
  def actual_manifest_line(line)
    return nil unless line

    rendered = PuppetLint::Data.tokens.map(&:to_manifest).join
    rendered.split("\n", -1)[line - 1]
  end

  private

  # Public: Provides the tokenised manifest to the check plugins.
  #
  # Returns an Array of PuppetLint::Lexer::Token objects.
  def tokens
    # When called from a plugins `check` method, the tokens array returned should be a (shallow) copy
    called_from_check = (caller_locations(1..1).first.base_label == 'check')
    PuppetLint::Data.tokens(duplicate: called_from_check)
  end

  def add_token(index, token)
    PuppetLint::Data.insert(index, token)
  end

  def remove_token(token)
    PuppetLint::Data.delete(token)
  end

  # Public: Provides the resource titles to the check plugins.
  #
  # Returns an Array of PuppetLint::Lexer::Token objects.
  def title_tokens
    PuppetLint::Data.title_tokens
  end

  # Public: Provides positional information for any resource declarations in
  # the tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def resource_indexes
    PuppetLint::Data.resource_indexes
  end

  # Public: Provides positional information for any class definitions in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def class_indexes
    PuppetLint::Data.class_indexes
  end

  # Public: Provides positional information for any defined type definitions in
  # the tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def defined_type_indexes
    PuppetLint::Data.defined_type_indexes
  end

  # Public: Provides positional information for any node definitions in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def node_indexes
    PuppetLint::Data.node_indexes
  end

  # Public: Provides positional information for any array definitions in the
  # tokens array to the check plugins.
  #
  # Returns an array of hashes containing the position information.
  def array_indexes
    PuppetLint::Data.array_indexes
  end

  # Public: Provides positional information for any hash definitions in the
  # tokens array to the check plugins.
  #
  # Returns an array of hashes containing the position information.
  def hash_indexes
    PuppetLint::Data.hash_indexes
  end

  # Public: Provides positional information for any default definitions in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def defaults_indexes
    PuppetLint::Data.defaults_indexes
  end

  # Public: Provides positional information for any function definition in the
  # tokens array to the check plugins.
  #
  # Returns an Array of Hashes containing the position information.
  def function_indexes
    PuppetLint::Data.function_indexes
  end

  # Public: Provides the expanded path of the file being analysed to check
  # plugins.
  #
  # Returns the String path.
  def fullpath
    PuppetLint::Data.fullpath
  end

  # Public: Provides the path of the file being analysed as it was provided to
  # puppet-lint to the check plugins.
  #
  # Returns the String path.
  def path
    PuppetLint::Data.path
  end

  # Public: Provides the name of the file being analysed to the check plugins.
  #
  # Returns the String file name.
  def filename
    PuppetLint::Data.filename
  end

  # Public: Provides a list of formatting tokens to the check plugins.
  #
  # Returns an Array of Symbol token types.
  def formatting_tokens
    PuppetLint::Data.formatting_tokens
  end

  # Public: Provides a list of manifest lines to the check plugins.
  #
  # Returns an Array of manifest lines.
  def manifest_lines
    PuppetLint::Data.manifest_lines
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

    @problem_targets[problem.object_id] = target_identity(problem)
    @problems << problem
  end
end
