require "minitest/autorun"
require "tmpdir"
require "fileutils"

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))

require "dotenv"
require "dotenv/template"

class EnvTemplateTest < Minitest::Test
  def write_env(content)
    @dir = Dir.mktmpdir("dotenv-template-test")
    @origin = File.join(@dir, "draft.env")
    @template = "#{@origin}.template"
    File.write(@origin, content)
    Dotenv::EnvTemplate.new(@origin).create_template
    File.read(@template)
  end

  def teardown
    FileUtils.remove_entry(@dir) if @dir && Dir.exist?(@dir)
  end

  def test_acceptance_case_keeps_only_real_keys_with_export_and_group_notes
    content = <<~ENV
      # group
      export BOOT_NOTE="line1
      INNER_LABEL=x
      line3"
      # between
      NEXT_JOB=new
    ENV

    template = write_env(content)

    assert_equal <<~TEMPLATE, template
      # group
      export BOOT_NOTE=BOOT_NOTE
      # between
      NEXT_JOB=NEXT_JOB
    TEMPLATE

    parsed = Dotenv.parse(@template)
    assert_equal %w[BOOT_NOTE NEXT_JOB], parsed.keys
    assert_equal "BOOT_NOTE", parsed["BOOT_NOTE"]
    assert_equal "NEXT_JOB", parsed["NEXT_JOB"]
    assert_includes template, "export BOOT_NOTE"
    refute_includes template, "INNER_LABEL"
    refute_includes template, "line1"
    refute_includes template, "line3"
    refute_includes template, "new"

    comment_lines = template.lines.grep(/^#/).map(&:strip)
    assert_equal ["# group", "# between"], comment_lines
    assert_operator template.index("export BOOT_NOTE"), :<, template.index("# between")
    assert_operator template.index("# between"), :<, template.index("NEXT_JOB=")
  end

  def test_comment_markers_inside_multiline_values_do_not_become_template_comments
    content = <<~ENV
      # top group
      export NOTE="opening line
      # this looks like a comment but is inside the value
      DECOY_LABEL=x
      closing line with a # hash inside"
      # group after the note
      REAL_JOB=value
    ENV

    template = write_env(content)

    assert_equal <<~TEMPLATE, template
      # top group
      export NOTE=NOTE
      # group after the note
      REAL_JOB=REAL_JOB
    TEMPLATE

    assert_equal %w[NOTE REAL_JOB], Dotenv.parse(@template).keys
    refute_includes template, "DECOY_LABEL"
    refute_includes template, "looks like a comment"
    refute_includes template, "hash inside"
    assert_equal ["# top group", "# group after the note"],
                 template.lines.grep(/^#/).map(&:strip)
  end

  def test_preserves_blank_lines_comment_text_and_indentation
    content = "\n#Heading comment\n#Heading=comment\n  # indented comment\n" \
              "FOO=BAR\nFOO2=BAR2"

    template = write_env(content)

    assert_equal "\n#Heading comment\n#Heading=comment\n  # indented comment\n" \
                 "FOO=FOO\nFOO2=FOO2\n", template
  end

  def test_repeated_keys_keep_declaration_order_and_interleaved_comments
    content = <<~ENV
      FOO=first
      # note between the two declarations
      FOO=second
      BAR=bar
    ENV

    first = write_env(content)
    second = write_env(content)

    assert_equal first, second
    assert_equal <<~TEMPLATE, first
      FOO=FOO
      # note between the two declarations
      FOO=FOO
      BAR=BAR
    TEMPLATE

    foo_lines = first.lines.grep(/\AFOO=/)
    assert_equal 2, foo_lines.size
    assert_operator first.index("FOO=FOO"), :<, first.index("# note between")
    assert_operator first.index("# note between"), :<, first.rindex("FOO=FOO")
    assert_equal %w[FOO BAR], Dotenv.parse(@template).keys
  end

  def test_template_generation_ignores_dynamic_value_syntax
    ENV["GSB_TEMPLATE_SECRET"] = "env-secret"
    content = "COMMAND=$(echo should-not-run)\n" \
              "VARIABLE=$GSB_TEMPLATE_SECRET\n" \
              "BRACED=${GSB_TEMPLATE_SECRET}\n" \
              "ESCAPED=\\$GSB_TEMPLATE_SECRET\n" \
              "PLAIN=ok\n"

    template = write_env(content)

    assert_equal "COMMAND=COMMAND\nVARIABLE=VARIABLE\nBRACED=BRACED\n" \
                 "ESCAPED=ESCAPED\nPLAIN=PLAIN\n", template
    refute_includes template, "should-not-run"
    refute_includes template, "env-secret"
    refute_includes template, "GSB_TEMPLATE_SECRET"
    assert_equal %w[COMMAND VARIABLE BRACED ESCAPED PLAIN], Dotenv.parse(@template).keys
    assert_equal "env-secret", ENV["GSB_TEMPLATE_SECRET"]
  ensure
    ENV.delete("GSB_TEMPLATE_SECRET")
  end

  def test_single_quoted_multiline_value_is_one_field
    content = <<~ENV
      export SINGLE='line one
      NOT_A_KEY=ignored
      line three'
      AFTER=yes
    ENV

    template = write_env(content)

    assert_equal <<~TEMPLATE, template
      export SINGLE=SINGLE
      AFTER=AFTER
    TEMPLATE
    assert_equal %w[SINGLE AFTER], Dotenv.parse(@template).keys
    refute_includes template, "NOT_A_KEY"
  end
end
