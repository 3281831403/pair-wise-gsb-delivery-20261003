# frozen_string_literal: true
require 'net/smtp'
require 'test/unit'

module Net
  class SMTP
    class TestCapabilities < Test::Unit::TestCase
      def response_with_conflict
        Response.parse(
          "250-ubuntu-desktop\n" \
          "250-SIZE 120\n" \
          "250-PIPELINING\n" \
          "250-PIPELINING\n" \
          "250-SIZE 80\n" \
          "250 DSN\n"
        )
      end

      def test_strict_reading_flags_size_conflict_with_sources
        caps = response_with_conflict.verified_capabilities
        size = caps['SIZE']

        assert size.conflict?
        assert !size.confirmed?
        assert_equal ['250-SIZE 120', '250-SIZE 80'],
                     size.conflicting_declarations.map(&:line)
        assert_equal [0, 3], size.conflicting_declarations.map(&:index)
        assert_equal [80, 120], size.threshold_values
        assert_nil size.threshold
      end

      def test_duplicate_bare_switch_is_shown_once_and_usable
        caps = response_with_conflict.verified_capabilities

        assert_equal %w[PIPELINING SIZE], caps.keywords.sort
        pipelining = caps['PIPELINING']
        assert pipelining.switch?
        assert pipelining.confirmed?
        assert !pipelining.conflict?
        assert_equal 2, pipelining.declarations.length
        assert_equal [], pipelining.params
      end

      def test_conflict_does_not_invalidate_other_capabilities
        caps = response_with_conflict.verified_capabilities

        assert caps.confirmed?('PIPELINING')
        assert !caps.confirmed?('SIZE')
        assert_equal ['PIPELINING'],
                     caps.verified.map(&:keyword)
      end

      def test_conservative_strategy_uses_smaller_threshold_and_keeps_conflict
        caps = response_with_conflict.verified_capabilities

        assert_equal 80, caps.threshold('SIZE', strategy: :conservative)
        size = caps['SIZE']
        assert size.conflict?
        assert_equal 80, size.threshold(strategy: :conservative)
        assert_equal [80, 120], size.threshold_values

        conservative = caps.verified(strategy: :conservative).map(&:keyword)
        assert_equal %w[PIPELINING SIZE], conservative.sort
      end

      def test_conflict_error_points_to_raw_declarations
        error = assert_raise(Capabilities::ConflictError) do
          response_with_conflict.verified_capabilities['SIZE'].verify!
        end

        assert_equal 'SIZE', error.keyword
        assert_equal ['250-SIZE 120', '250-SIZE 80'],
                     error.declarations.map(&:line)
      end

      def test_keyword_case_does_not_change_identity
        res = Response.parse(
          "250-host\n250-size 100\n250-SIZE 100\n250-pipelining\n250 OK\n"
        )
        caps = res.verified_capabilities

        assert_equal %w[PIPELINING SIZE], caps.keywords.sort
        assert_equal caps['SIZE'].object_id, caps['size'].object_id
        assert caps['SIZE'].confirmed?
        assert_equal 100, caps.threshold('size')
      end

      def test_results_are_order_independent
        first = Response.parse(
          "250-host\n250-SIZE 120\n250-SIZE 80\n250-PIPELINING\n250 OK\n"
        ).verified_capabilities
        second = Response.parse(
          "250-host\n250-PIPELINING\n250-SIZE 80\n250-SIZE 120\n250 OK\n"
        ).verified_capabilities

        assert_equal first.keywords, second.keywords
        assert_equal first['SIZE'].threshold_values, second['SIZE'].threshold_values
        assert_nil first.threshold('SIZE')
        assert_equal 80, second.threshold('SIZE', strategy: :conservative)
      end

      def test_raw_lines_keep_receive_order
        caps = response_with_conflict.verified_capabilities

        assert_equal(
          ['250-SIZE 120', '250-PIPELINING', '250-PIPELINING',
           '250-SIZE 80'],
          caps.raw_lines
        )
        size_lines = caps['SIZE'].declarations.map(&:line)
        assert_equal ['250-SIZE 120', '250-SIZE 80'], size_lines
      end

      def test_extension_kinds_are_distinguished
        res = Response.parse(
          "250-host\n" \
          "250-PIPELINING\n" \
          "250-AUTH PLAIN LOGIN\n" \
          "250-AUTH XOAUTH2\n" \
          "250-SIZE 1024\n" \
          "250 OK\n"
        )
        caps = res.verified_capabilities

        assert caps['PIPELINING'].switch?
        assert caps['AUTH'].additive?
        assert_equal %w[LOGIN PLAIN XOAUTH2], caps['AUTH'].params
        assert caps['SIZE'].threshold?
        assert_equal 1024, caps.threshold('SIZE')
        assert caps.all?(&:confirmed?)
      end

      def test_consistent_threshold_is_confirmed_under_both_strategies
        res = Response.parse("250-host\n250-SIZE 100\n250-SIZE 100\n250 OK\n")
        caps = res.verified_capabilities

        assert caps['SIZE'].confirmed?
        assert_equal 100, caps.threshold('SIZE')
        assert_equal 100, caps.threshold('SIZE', strategy: :conservative)
      end

      def test_legacy_capabilities_keeps_last_declaration_wins
        res = response_with_conflict

        assert_equal ['80'], res.capabilities['SIZE']
        assert_equal [], res.capabilities['PIPELINING']
      end

      def test_legacy_capabilities_preserve_receive_order
        res = response_with_conflict

        assert_equal %w[SIZE PIPELINING DSN], res.capabilities.keys
      end

      def test_empty_response
        assert_equal({}, Response.parse('250 OK').capabilities)
        assert_equal [], Response.parse('250 OK').verified_capabilities.keywords
      end
    end
  end
end
