# frozen_string_literal: true
require 'set'
require 'mustermann/ast/translator'

module Mustermann
  module AST
    # Checks the AST for certain validations, like correct capture names.
    #
    # Internally a poor man's visitor (abusing translator to not have to implement a visitor).
    # @!visibility private
    class Validation < Translator
      # Runs validations.
      #
      # @param [Mustermann::AST::Node] ast to be validated
      # @return [Mustermann::AST::Node] the validated ast
      # @raise [Mustermann::AST::CompileError] if validation fails
      # @!visibility private
      def self.validate(ast)
        new.translate(ast)
        ast
      end

      # Plain objects (e.g. raw strings) and anonymous splats do not introduce a
      # named binding, so they contribute an empty set of names.
      translate(Object, :splat) { ::Set.new }

      # Sequences (the root payload, a group payload, or a plain array) are reached
      # together: every binding found in one element is in scope for the next, so
      # the name sets of all elements have to be disjoint.
      translate Array do
        t.disjoint?(node)
      end

      translate :node do
        t.disjoint?(Array(payload))
      end

      # The branches of a union are mutually exclusive: for any single input at
      # most one of them is entered. Bindings that only repeat across branches can
      # therefore safely share a name, while a name used twice within the *same*
      # branch is still ambiguous and has to be rejected.
      translate :union do
        payload.map { |branch| t(branch) }.inject(::Set.new, :union)
      end

      # An optional part is reached together with everything around it (it is a
      # choice between "present" and "empty", not between two named branches), so a
      # name bound inside it still conflicts with the same name outside of it.
      translate :optional do
        t(payload)
      end

      translate(:capture) do
        t.check_name(name, forbidden: ['captures', 'splat'])
        ::Set.new([name])
      end

      translate(:variable, :named_splat) do
        t.check_name(name, forbidden: 'captures')
        ::Set.new([name])
      end

      # Walks a sequence of sibling nodes that are all reached together, making
      # sure no capture name is bound more than once along the sequence.
      #
      # @param elements [Array] sibling nodes making up the sequence
      # @return [::Set<String>] all names bound in this sequence
      # @!visibility private
      def disjoint?(elements)
        seen = ::Set.new
        elements.each do |element|
          bound = translate(element)
          overlap = seen & bound
          raise CompileError, "can't use the same capture name twice" unless overlap.empty?
          seen.merge(bound)
        end
        seen
      end

      # @raise [Mustermann::CompileError] if name is not acceptable
      # @!visibility private
      def check_name(name, forbidden: EMPTY_ARRAY)
        raise CompileError, "capture name can't be empty" if name.nil? or name.empty?
        raise CompileError, "capture name must start with underscore or lower case letter" unless name =~ /^[a-z_]/
        raise CompileError, "capture name can't be #{name}" if Array(forbidden).include? name
      end
    end
  end
end
