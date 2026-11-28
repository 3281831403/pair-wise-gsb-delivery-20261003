# frozen_string_literal: true

require "dry/system/auto_registrar"
require "dry/system/errors"

RSpec.describe Dry::System::AutoRegistrar, "#finalize!" do
  let(:auto_registrar) { described_class.new(container) }

  let(:container) {
    Class.new(Dry::System::Container) {
      configure do |config|
        config.root = SPEC_ROOT.join("fixtures").realpath
        config.component_dirs.add "components" do |dir|
          dir.namespaces.add "test", key: nil
        end
      end
    }
  }

  it "registers components in the configured component dirs" do
    auto_registrar.finalize!

    expect(container["foo"]).to be_an_instance_of(Test::Foo)
    expect(container["bar"]).to be_an_instance_of(Test::Bar)
    expect(container["bar.baz"]).to be_an_instance_of(Test::Bar::Baz)

    expect { container["bar.abc"] }.to raise_error(
      Dry::System::ComponentNotLoadableError
    ).with_message(
      <<~ERROR_MESSAGE
        Component 'bar.abc' is not loadable.
        Looking for Test::Bar::Abc.

        You likely need to add:

            acronym('ABC')

        to your container's inflector, since we found a Test::Bar::ABC class.
      ERROR_MESSAGE
    )
  end

  it "doesn't re-register components previously registered via lazy loading" do
    expect(container["foo"]).to be_an_instance_of(Test::Foo)

    expect { auto_registrar.finalize! }.not_to raise_error

    expect(container["bar"]).to be_an_instance_of(Test::Bar)
    expect(container["bar.baz"]).to be_an_instance_of(Test::Bar::Baz)
  end
end

RSpec.describe Dry::System::AutoRegistrar, "#call" do
  subject(:auto_registrar) { described_class.new(container, path_equality: path_equality) }

  let(:path_equality) { described_class::PathEquality.new(case_insensitive: false) }

  let(:container) { Class.new(Dry::System::Container) }

  def namespace(path)
    Dry::System::Config::Namespace.new(path: path, key: nil, const: nil)
  end

  # Builds a lightweight component with just the surface the registrar touches. An
  # `instance:` value is supplied so the registered block can be resolved without
  # requiring a real source file from disk.
  def component(key, file_path, ns:, auto_register: true, instance: Object.new)
    options = {
      inflector: container.config.inflector,
      auto_register: auto_register,
      instance: ->(_component) { instance }
    }

    Dry::System::Component.new(
      Dry::System::Identifier.new(key),
      file_path: file_path,
      namespace: ns,
      **options
    )
  end

  def component_dir(components)
    dir = double("component_dir")
    yielded = components
    allow(dir).to receive(:each_component) { |&block| yielded.each(&block) }
    dir
  end

  describe "three kinds of inputs sharing a key" do
    context "two paths that differ only in case (same underlying file)" do
      let(:path_equality) { described_class::PathEquality.new(case_insensitive: true) }
      let(:ns) { namespace("admin") }

      let(:components) {
        [
          component("shared.thing", "C:/app/lib/Admin/Thing.rb", ns: ns),
          component("shared.thing", "c:/app/lib/admin/thing.rb", ns: ns)
        ]
      }

      it "registers the component only once" do
        auto_registrar.call(component_dir(components))

        expect(container.registered?("shared.thing")).to be true
        expect(container.keys.count { |key| key == "shared.thing" }).to eq 1
      end

      it "does not raise a duplicate component error" do
        expect { auto_registrar.call(component_dir(components)) }.not_to raise_error
      end

      it "keeps the first component's registration" do
        first_instance = Object.new
        components[0] = component(
          "shared.thing", "C:/app/lib/Admin/Thing.rb", ns: ns, instance: first_instance
        )

        auto_registrar.call(component_dir(components))

        expect(container["shared.thing"]).to be first_instance
      end
    end

    context "two distinct source files in the same namespace producing the same key" do
      let(:ns) { namespace("admin") }
      let(:first_path) { "/app/lib/admin/thing.rb" }
      let(:second_path) { "/app/lib/admin/sub/thing.rb" }

      let(:components) {
        [
          component("shared.thing", first_path, ns: ns),
          component("shared.thing", second_path, ns: ns)
        ]
      }

      it "raises a duplicate component error naming both source files" do
        quoted_key = "shared.thing".inspect

        expect { auto_registrar.call(component_dir(components)) }.to raise_error(
          Dry::System::DuplicateComponentError
        ) { |error|
          expect(error.key).to eq "shared.thing"
          expect(error.existing_path).to eq first_path
          expect(error.duplicate_path).to eq second_path
          expect(error.message).to eq(
            "Component #{quoted_key} was found in multiple source files:\n" \
            "  #{first_path}\n" \
            "  #{second_path}"
          )
        }
      end

      it "does not register any components while a conflict remains" do
        expect {
          begin
            auto_registrar.call(component_dir(components))
          rescue Dry::System::DuplicateComponentError
            nil
          end
        }.not_to change { container.registered?("shared.thing") }.from(false)
      end

      context "when the paths only differ in case but the comparator is case-sensitive" do
        let(:first_path) { "/app/lib/Shared/Thing.rb" }
        let(:second_path) { "/app/lib/shared/thing.rb" }

        it "treats them as distinct files and reports the conflict" do
          expect { auto_registrar.call(component_dir(components)) }.to raise_error(
            Dry::System::DuplicateComponentError
          ) { |error|
            expect(error.existing_path).to eq first_path
            expect(error.duplicate_path).to eq second_path
          }
        end
      end
    end

    context "the same key provided by different namespaces" do
      let(:admin_ns) { namespace("admin") }
      let(:billing_ns) { namespace("billing") }

      let(:admin_instance) { Object.new }
      let(:billing_instance) { Object.new }

      let(:components) {
        [
          component("thing", "/app/lib/admin/thing.rb", ns: admin_ns, instance: admin_instance),
          component("thing", "/app/lib/billing/thing.rb", ns: billing_ns, instance: billing_instance)
        ]
      }

      it "registers the key only once, preferring the earlier namespace" do
        auto_registrar.call(component_dir(components))

        expect(container.keys.count { |key| key == "thing" }).to eq 1
        expect(container["thing"]).to be admin_instance
      end

      it "does not treat the overlap as a conflict" do
        expect { auto_registrar.call(component_dir(components)) }.not_to raise_error
      end
    end

    context "components with distinct keys from different namespaces" do
      let(:admin_ns) { namespace("admin") }
      let(:billing_ns) { namespace("billing") }

      let(:components) {
        [
          component("admin.thing", "/app/lib/admin/thing.rb", ns: admin_ns),
          component("billing.thing", "/app/lib/billing/thing.rb", ns: billing_ns),
          component("admin.other", "/app/lib/admin/other.rb", ns: admin_ns)
        ]
      }

      it "registers every component independently" do
        auto_registrar.call(component_dir(components))

        expect(container.registered?("admin.thing")).to be true
        expect(container.registered?("billing.thing")).to be true
        expect(container.registered?("admin.other")).to be true
      end

      it "resolves each retained key" do
        instances = components.map { Object.new }

        rebuilt = components.each_with_index.map { |c, index|
          component(c.key, c.file_path, ns: c.namespace, instance: instances[index])
        }

        auto_registrar.call(component_dir(rebuilt))

        expect(container["admin.thing"]).to be instances[0]
        expect(container["billing.thing"]).to be instances[1]
        expect(container["admin.other"]).to be instances[2]
      end
    end

    context "a real conflict alongside unrelated, valid registrations" do
      let(:admin_ns) { namespace("admin") }
      let(:ok_ns) { namespace("ok") }

      let(:components) {
        [
          component("ok.service", "/app/lib/ok/service.rb", ns: ok_ns),
          component("clash.thing", "/app/lib/admin/a/thing.rb", ns: admin_ns),
          component("clash.thing", "/app/lib/admin/b/thing.rb", ns: admin_ns)
        ]
      }

      it "reports only the clashing key and names its two sources" do
        expect { auto_registrar.call(component_dir(components)) }.to raise_error(
          Dry::System::DuplicateComponentError
        ) { |error|
          message = error.message

          expect(message).to include "clash.thing"
          expect(message).to include "/app/lib/admin/a/thing.rb"
          expect(message).to include "/app/lib/admin/b/thing.rb"
          expect(message).not_to include "ok.service"
        }
      end
    end

    context "components excluded from auto-registration" do
      let(:ns) { namespace("admin") }

      let(:components) {
        [
          component("manual.thing", "/app/lib/a/thing.rb", ns: ns, auto_register: false),
          component("manual.thing", "/app/lib/b/thing.rb", ns: ns, auto_register: false)
        ]
      }

      it "ignores them entirely" do
        expect { auto_registrar.call(component_dir(components)) }.not_to raise_error
        expect(container.registered?("manual.thing")).to be false
      end
    end
  end

  describe "multiple conflicts reported together" do
    let(:ns) { namespace("admin") }

    let(:components) {
      [
        component("one.thing", "/app/lib/admin/a/one.rb", ns: ns),
        component("one.thing", "/app/lib/admin/b/one.rb", ns: ns),
        component("two.thing", "/app/lib/admin/a/two.rb", ns: ns),
        component("two.thing", "/app/lib/admin/b/two.rb", ns: ns)
      ]
    }

    it "includes every conflicting key and both of its sources" do
      expect { auto_registrar.call(component_dir(components)) }.to raise_error(
        Dry::System::DuplicateComponentError
      ) { |error|
        expect(error.conflicts.map(&:key)).to eq %w[one.thing two.thing]

        expect(error.conflicts[0].existing_path).to eq "/app/lib/admin/a/one.rb"
        expect(error.conflicts[0].duplicate_path).to eq "/app/lib/admin/b/one.rb"

        expect(error.conflicts[1].existing_path).to eq "/app/lib/admin/a/two.rb"
        expect(error.conflicts[1].duplicate_path).to eq "/app/lib/admin/b/two.rb"
      }
    end
  end
end

RSpec.describe Dry::System::AutoRegistrar::PathEquality do
  describe ".default" do
    it "is case-insensitive on case-insensitive filesystems (Windows)" do
      allow(described_class).to receive(:case_insensitive_filesystem?).and_return(true)

      expect(described_class.default).to eq described_class.new(case_insensitive: true)
    end

    it "is case-sensitive on case-sensitive filesystems" do
      allow(described_class).to receive(:case_insensitive_filesystem?).and_return(false)

      expect(described_class.default).to eq described_class.new(case_insensitive: false)
    end
  end
  describe "#call" do
    it "compares exactly when case-sensitive" do
      equality = described_class.new(case_insensitive: false)

      expect(equality.call("/Lib/Foo.rb", "/Lib/Foo.rb")).to be true
      expect(equality.call("/Lib/Foo.rb", "/lib/foo.rb")).to be false
    end

    it "ignores case when case-insensitive (Windows semantics)" do
      equality = described_class.new(case_insensitive: true)

      expect(equality.call("C:/Lib/Foo.rb", "c:/lib/foo.rb")).to be true
      expect(equality.call("C:/Lib/Foo.rb", "C:/Lib/Bar.rb")).to be false
    end

    it "accepts Pathname arguments" do
      equality = described_class.new(case_insensitive: true)
      pathname = Pathname("C:/Lib/Foo.rb")

      expect(equality.call(pathname, "c:/lib/foo.rb")).to be true
    end
  end
end

RSpec.describe Dry::System::AutoRegistrar, "using the local file tree" do
  let(:root) { make_tmp_directory }

  let(:container) {
    dir_root = root

    Class.new(Dry::System::Container) {
      configure do |config|
        config.root = dir_root
        config.component_dirs.add "lib" do |dir|
          dir.add_to_load_path = false
          # Both path namespaces collapse their path prefix from the key, so the two
          # `thing.rb` files (one per namespace) produce the same key from distinct
          # sources, while `service.rb` contributes a separate key.
          dir.namespaces.add "admin", key: nil
          dir.namespaces.add "billing", key: nil
          dir.instance = ->(component) { component.key }
        end
      end
    }
  }

  before do
    with_directory(root) do
      write "lib/admin/thing.rb", "# admin thing\n"
      write "lib/billing/thing.rb", "# billing thing\n"
      write "lib/admin/service.rb", "# admin service\n"
    end
  end

  context "with the default Windows (case-insensitive) path comparison" do
    let(:auto_registrar) { described_class.new(container) }

    it "keeps the legal cross-namespace key (earlier namespace wins) and resolves all keys" do
      # The two `thing.rb` files come from different namespaces, which may each declare
      # the same key. This is a legitimate registration, not a conflict, so finalization
      # succeeds and every surviving key is resolvable.
      expect { auto_registrar.finalize! }.not_to raise_error

      expect(container["thing"]).to eq "thing"
      expect(container["service"]).to eq "service"
      expect(container.keys).to contain_exactly("thing", "service")
    end
  end

  context "with a replaced, case-sensitive path comparison" do
    let(:auto_registrar) {
      described_class.new(container, path_equality: described_class::PathEquality.new(
        case_insensitive: false
      ))
    }

    it "preserves the same first-namespace-wins result regardless of path case handling" do
      expect { auto_registrar.finalize! }.not_to raise_error

      expect(container["thing"]).to eq "thing"
      expect(container["service"]).to eq "service"
    end
  end
end
