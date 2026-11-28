# frozen_string_literal: true

require "dry/system/errors"

module Dry
  module System
    RSpec.describe "Errors" do
      describe DuplicateComponentError do
        let(:conflicts) {
          [
            ["thing", "/app/admin/thing.rb", "/app/admin/sub/thing.rb"],
            ["other", "/app/admin/a/other.rb", "/app/admin/b/other.rb"]
          ]
        }

        subject { described_class.new(conflicts) }

        it "exposes every conflict with its key and both source paths" do
          expect(subject.conflicts.map(&:key)).to eq %w[thing other]

          expect(subject.conflicts.first.existing_path).to eq "/app/admin/thing.rb"
          expect(subject.conflicts.first.duplicate_path).to eq "/app/admin/sub/thing.rb"
        end

        it "delegates the key and paths of the first conflict" do
          expect(subject.key).to eq "thing"
          expect(subject.existing_path).to eq "/app/admin/thing.rb"
          expect(subject.duplicate_path).to eq "/app/admin/sub/thing.rb"
        end

        it "names both sources of each conflicting key in its message" do
          expect(subject.message).to eq(
            <<~MESSAGE.chomp
              Component "thing" was found in multiple source files:
                /app/admin/thing.rb
                /app/admin/sub/thing.rb

              Component "other" was found in multiple source files:
                /app/admin/a/other.rb
                /app/admin/b/other.rb
            MESSAGE
          )
        end

        it "stringifies Pathname sources" do
          error = described_class.new(
            [["thing", Pathname("/a/thing.rb"), Pathname("/b/thing.rb")]]
          )

          expect(error.existing_path).to eq "/a/thing.rb"
          expect(error.duplicate_path).to eq "/b/thing.rb"
        end
      end

      describe ComponentNotLoadableError do
        let(:component) { instance_double(Dry::System::Component, key: key) }
        let(:error) { instance_double(NameError, name: "Foo", receiver: "Test") }
        subject { described_class.new(component, error, corrections: corrections) }

        describe "without corrections" do
          let(:corrections) { [] }
          let(:key) { "test.foo" }

          it do
            expect(subject.message).to eq(
              "Component 'test.foo' is not loadable.\n" \
              "Looking for Test::Foo."
            )
          end
        end

        describe "with corrections" do
          describe "acronym" do
            describe "single class name correction" do
              let(:corrections) { ["Test::FOO"] }
              let(:key) { "test.foo" }

              it do
                expect(subject.message).to eq(
                  <<~ERROR_MESSAGE
                    Component 'test.foo' is not loadable.
                    Looking for Test::Foo.

                    You likely need to add:

                        acronym('FOO')

                    to your container's inflector, since we found a Test::FOO class.
                  ERROR_MESSAGE
                )
              end
            end

            describe "module and class name correction" do
              let(:error) { instance_double(NameError, name: "Foo", receiver: "Test::Api") }
              let(:corrections) { ["Test::API::FOO"] }
              let(:key) { "test.api.foo" }

              it do
                expect(subject.message).to eq(
                  <<~ERROR_MESSAGE
                    Component 'test.api.foo' is not loadable.
                    Looking for Test::Api::Foo.

                    You likely need to add:

                        acronym('API', 'FOO')

                    to your container's inflector, since we found a Test::API::FOO class.
                  ERROR_MESSAGE
                )
              end
            end
          end

          describe "typo" do
            let(:corrections) { ["Test::Fon", "Test::Flo"] }
            let(:key) { "test.foo" }

            it do
              expect(subject.message).to eq(
                <<~ERROR_MESSAGE.chomp
                  Component 'test.foo' is not loadable.
                  Looking for Test::Foo.

                  Did you mean?  Test::Fon
                                 Test::Flo
                ERROR_MESSAGE
              )
            end
          end
        end
      end
    end
  end
end
