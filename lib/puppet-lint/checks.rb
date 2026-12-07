require 'puppet-lint/checkplugin'

# Internal: Various methods that orchestrate the actions of the puppet-lint
# check plugins.
class PuppetLint::Checks
  # Public: Get an Array of problem Hashes.
  attr_accessor :problems

  YAML_COMPATIBLE_CHECKS = [:legacy_facts].freeze
  CROSS_REGION_CHECKS = Set[:code_on_top_scope, :documentation, :variable_scope].freeze

  # Public: Initialise a new PuppetLint::Checks object.
  def initialize
    @problems = []
  end

  # Internal: Tokenise the manifest code and prepare it for checking.
  #
  # path    - The path to the file as passed to puppet-lint as a String.
  # content - The String manifest code to be checked.
  #
  # Returns nothing.
  def load_data(path, content)
    lexer = PuppetLint::Lexer.new
    PuppetLint::Data.path = path
    PuppetLint::Data.manifest_lines = content.split("\n", -1)
    PuppetLint::Data.reset_parse_state
    PuppetLint::Lexer.heredoc_queue.clear
    begin
      PuppetLint::Data.tokens = lexer.tokenise(content)
      PuppetLint::Data.parse_control_comments
    rescue PuppetLint::LexerError => e
      if e.offset.nil?
        problems << syntax_problem(e)
        PuppetLint::Data.tokens = []
      else
        recover_data(lexer, content, e)
      end
    end
  end

  # Internal: Run the lint checks over the manifest or YAML code.
  #
  # fileinfo - The path to the file as passed to puppet-lint as a String.
  # data     - The String manifest or YAML code to be checked.
  #
  # Returns an Array of problem Hashes.
  def run(fileinfo, data)
    checks_run = []
    if File.extname(fileinfo).downcase.match?(%r{\.ya?ml$})
      PuppetLint::Data.path = fileinfo
      PuppetLint::Data.manifest_lines = data.split("\n", -1)

      enabled_checks.select { |check| YAML_COMPATIBLE_CHECKS.include?(check) }.each do |check|
        klass = PuppetLint.configuration.check_object[check].new
        # FIXME: shadowing #problems
        problems = klass.run
        checks_run << [klass, problems]
      end
    else
      load_data(fileinfo, data)

      if PuppetLint::Data.partial_parse?
        run_partial_checks
      else
        enabled_checks.each do |check|
          klass = PuppetLint.configuration.check_object[check].new
          # FIXME: shadowing #problems
          problems = klass.run
          checks_run << [klass, problems]
        end
      end
    end
    checks_run.each do |klass, problems|
      if PuppetLint.configuration.fix && PuppetLint.supports_fixes?(fileinfo)
        @problems.concat(klass.fix_problems)
      else
        @problems.concat(problems)
      end
    end

    @problems
  rescue PuppetLint::SyntaxError => e
    @problems << syntax_problem(e.token, fileinfo)

    @problems
  rescue StandardError => e
    $stdout.puts <<-END.gsub(%r{^ {6}}, '')
      Whoops! It looks like puppet-lint has encountered an error that it doesn't
      know how to handle. Please open an issue at https://github.com/puppetlabs/puppet-lint
      and paste the following output into the issue description.
      ---
      puppet-lint version: #{PuppetLint::VERSION}
      ruby version: #{RUBY_VERSION}-p#{RUBY_PATCHLEVEL}
      platform: #{RUBY_PLATFORM}
      file path: #{fileinfo}
    END

    if File.readable?(fileinfo)
      $stdout.puts [
        'file contents:',
        '```',
        File.read(fileinfo),
        '```',
      ].join("\n")
    end

    $stdout.puts [
      'error:',
      '```',
      "#{e.class}: #{e.message}",
      e.backtrace.join("\n"),
      '```',
    ].join("\n")

    exit 1
  end

  # Internal: Get a list of checks that have not been disabled.
  #
  # Returns an Array of String check names.
  def enabled_checks
    @enabled_checks ||= PuppetLint.configuration.checks.select do |check|
      PuppetLint.configuration.send(:"#{check}_enabled?")
    end
  end

  # Internal: Render the fixed manifest.
  #
  # Returns the manifest as a String.
  def manifest
    PuppetLint::Data.tokens.map(&:to_manifest).join
  end

  private

  def recover_data(lexer, content, first_error)
    result = lexer.recover(content, first_error)
    PuppetLint::Data.partial_parse = result
    PuppetLint::Data.tokens = result.tokens
    PuppetLint::Data.parse_control_comments

    result.errors.each do |error|
      problems << syntax_problem(error) unless problems.any? { |problem| syntax_problem_key(problem) == syntax_error_key(error) }
    end
  end

  def run_partial_checks
    skipped_checks = enabled_checks.select { |check| !partial_safe_check?(check) }
    PuppetLint::Data.skipped_checks = skipped_checks
    annotate_syntax_problems(skipped_checks)

    combined_tokens = PuppetLint::Data.tokens
    checks = enabled_checks - skipped_checks

    PuppetLint::Data.confirmed_regions.each do |region|
      PuppetLint::Data.tokens = region.tokens

      checks.each do |check|
        klass = PuppetLint.configuration.check_object[check].new
        begin
          check_problems = klass.run
        rescue PuppetLint::SyntaxError => e
          problems << syntax_problem(e.token) unless problems.any? { |problem| syntax_problem_key(problem) == [e.token.line, e.token.column] }
          break
        end

        check_problems.each do |problem|
          problem[:partial] = true
          problem[:scope] = :fragment
        end
        @problems.concat(check_problems)
      end
    end

    PuppetLint::Data.tokens = combined_tokens
  end

  def annotate_syntax_problems(skipped_checks)
    problems.each do |problem|
      next unless problem[:check] == :syntax

      problem[:partial] = true
      problem[:scope] = :fragment
      problem[:skipped_checks] = skipped_checks
    end
  end

  def partial_safe_check?(check)
    return false if CROSS_REGION_CHECKS.include?(check)

    klass = PuppetLint.configuration.check_object[check]
    return false if klass.const_defined?(:PARTIAL_SCOPE, false) && klass.const_get(:PARTIAL_SCOPE, false) == :cross_region

    true
  end

  def syntax_problem(token_or_error, fileinfo = PuppetLint::Data.path)
    message = if token_or_error.respond_to?(:reason) && !token_or_error.reason.nil?
                "Syntax error (#{token_or_error.reason})"
              else
                'Syntax error'
              end

    line = token_or_error.respond_to?(:line_no) ? token_or_error.line_no : token_or_error.line
    column = token_or_error.respond_to?(:column) ? token_or_error.column : token_or_error.column

    {
      kind: :error,
      check: :syntax,
      message:,
      line:,
      column:,
      fullpath: File.expand_path(fileinfo.to_s, ENV.fetch('PWD', nil)),
      path: fileinfo,
      filename: fileinfo.nil? ? nil : File.basename(fileinfo.to_s),
    }
  end

  def syntax_error_key(error)
    [error.line_no, error.column, error.reason]
  end

  def syntax_problem_key(problem)
    reason = problem[:message].sub(%r{\ASyntax error \(}, '').sub(%r{\)\z}, '') if problem[:message].start_with?('Syntax error (')
    [problem[:line], problem[:column], reason]
  end
end
