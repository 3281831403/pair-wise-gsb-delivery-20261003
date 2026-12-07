require 'spec_helper'

describe PuppetLint::Data do
  subject(:data) { described_class }

  let(:lexer) { PuppetLint::Lexer.new }

  def parse_control_comments(code)
    data.tokens = lexer.tokenise(code)
    data.manifest_lines = code.split("\n", -1)
    data.parse_control_comments
    data.ignore_overrides
  end

  describe '.parse_control_comments' do
    context 'with nested blocks for different checks' do
      let(:code) do
        <<~MANIFEST
          # lint:ignore:quoted_booleans outer reason
          # lint:ignore:double_quoted_strings inner reason
          'true'
          "true"
          # lint:endignore
          'true'
          "true"
          # lint:endignore
        MANIFEST
      end

      it 'only disables the inner check while its block is open' do
        overrides = parse_control_comments(code)

        expect(overrides[:double_quoted_strings].keys).to contain_exactly(2, 3, 4, 5)
        expect(overrides[:double_quoted_strings].values.uniq).to eq(['inner reason'])
      end

      it 'keeps the outer check active across the inner block' do
        overrides = parse_control_comments(code)

        expect(overrides[:quoted_booleans].keys).to eq((1..8).to_a)
        expect(overrides[:quoted_booleans].values.uniq).to eq(['outer reason'])
      end
    end

    context 'with a nested block for the same check' do
      let(:code) do
        <<~MANIFEST
          # lint:ignore:quoted_booleans outer reason
          'true'
          # lint:ignore:quoted_booleans inner reason
          'true'
          # lint:endignore
          'true'
          # lint:endignore
        MANIFEST
      end

      it 'restores the outer reason as soon as the inner block ends' do
        overrides = parse_control_comments(code)

        expect(overrides[:quoted_booleans][1]).to eq('outer reason')
        expect(overrides[:quoted_booleans][2]).to eq('outer reason')
        expect(overrides[:quoted_booleans][3]).to eq('inner reason')
        expect(overrides[:quoted_booleans][4]).to eq('inner reason')
        expect(overrides[:quoted_booleans][5]).to eq('inner reason')
        expect(overrides[:quoted_booleans][6]).to eq('outer reason')
        expect(overrides[:quoted_booleans][7]).to eq('outer reason')
      end
    end

    context 'with an end of line control comment inside a block' do
      let(:code) do
        <<~MANIFEST
          # lint:ignore:quoted_booleans outer reason
          'true' # lint:ignore:quoted_booleans inline reason
          'true'
          # lint:endignore
        MANIFEST
      end

      it 'keeps the end of line reason on its own line only' do
        overrides = parse_control_comments(code)

        expect(overrides[:quoted_booleans][1]).to eq('outer reason')
        expect(overrides[:quoted_booleans][2]).to eq('inline reason')
        expect(overrides[:quoted_booleans][3]).to eq('outer reason')
        expect(overrides[:quoted_booleans][4]).to eq('outer reason')
      end
    end

    context 'with a lint:endignore comment without an opening comment' do
      let(:code) { "# lint:endignore\n'true'\n" }

      it 'warns at the endignore comment and does not ignore the check' do
        overrides = nil
        expect { overrides = parse_control_comments(code) }.to output(
          /WARNING: lint:endignore comment with no opening lint:ignore:<check> comment found on line 1/
        ).to_stderr

        expect(overrides[:quoted_booleans]).to be_empty
      end
    end

    context 'with unterminated block comments' do
      let(:code) do
        <<~MANIFEST
          # lint:ignore:quoted_booleans outer reason
          # lint:ignore:double_quoted_strings inner reason
          'true'
        MANIFEST
      end

      it 'warns for every unclosed opening comment' do
        warning = /WARNING:.*no closing lint:endignore comment/m
        expect { parse_control_comments(code) }.to output(warning).to_stderr

        expect { parse_control_comments(code) }.to output(
          /lint:ignore:quoted_booleans comment on line 1.*lint:ignore:double_quoted_strings comment on line 2/m
        ).to_stderr
      end
    end

    context 'with a single legacy control block' do
      let(:code) do
        <<~MANIFEST
          # lint:ignore:quoted_booleans
          'true'
          # lint:endignore
        MANIFEST
      end

      it 'ignores every line between the control comments with an empty reason' do
        overrides = parse_control_comments(code)

        expect(overrides[:quoted_booleans]).to eq(1 => '', 2 => '', 3 => '')
      end
    end
  end
end
