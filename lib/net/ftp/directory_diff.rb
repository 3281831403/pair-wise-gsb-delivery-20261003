# frozen_string_literal: true

class Net::FTP
  #
  # A value object describing one fully or partially enumerated directory.
  #
  # It is intentionally built from the MLSxEntry objects that a caller has
  # already parsed with Net::FTP#mlsd (or Net::FTP#mlst), so the directory
  # difference engine never performs any network I/O on its own.
  #
  # +entries+:: the MLSxEntry objects returned by the listing.  The array and
  #             its members are never modified.
  # +generation+:: the server generation (for example a CWD session, a
  #                 connection id, or an opaque token chosen by the caller)
  #                 during which +unique+ fact values are comparable.  The
  #                 +unique+ fact is only meaningful within a single
  #                 generation, so it must never be matched across different
  #                 generations.
  # +complete+:: +true+ when the whole directory was enumerated, and +false+
  #               when the listing could only be read partially (for example
  #               because the data connection failed halfway through).
  #
  class DirectorySnapshot
    attr_reader :entries, :generation, :complete

    def initialize(entries, generation: nil, complete: true)
      @entries = entries
      @generation = generation
      @complete = complete
    end

    def complete?
      @complete
    end

    # Only regular files participate in rename detection.  The current and
    # parent directory entries (cdir/pdir) and ordinary subdirectories are
    # filtered out.
    def file_entries
      @entries.select(&:file?)
    end
  end

  #
  # Computes the difference between two DirectorySnapshot objects.
  #
  # The primary goal is to recognize when an object was merely renamed (and
  # therefore does not have to be downloaded again), while never reporting a
  # rename unless the two entries can be matched to the same object.
  #
  # Two matching strengths are used:
  #
  # +strong+:: both entries carry the same +unique+ fact, the snapshots belong
  #            to the same generation, and the identifier is unambiguous (see
  #            DirectoryDiff::Result#ambiguities).  This is the strongest clue
  #            the protocol provides.
  # +weak+::   no usable +unique+ fact is available for either side, but both
  #            regular files have the same type, size, and modification time,
  #            and the pair is a one-to-one match.  This is an explicit,
  #            deliberately weaker heuristic, and every result it produces is
  #            marked as such through Rename#weak?.
  #
  # A +unique+ fact is never matched across different generations, and no
  # rename at all is reported across generations: an identifier reused by an
  # unrelated object in another generation must not be treated as a move.
  # Within one generation a weak match is never used when either side carries
  # a +unique+ fact.
  #
  class DirectoryDiff
    #
    # A single detected (or candidate) rename.
    #
    class Rename
      attr_reader :old_entry, :new_entry, :confidence, :basis, :status

      def initialize(old_entry, new_entry, confidence, basis, status)
        @old_entry = old_entry
        @new_entry = new_entry
        @confidence = confidence
        @basis = basis
        @status = status
      end

      def old_path
        @old_entry.pathname
      end

      def new_path
        @new_entry.pathname
      end

      # +:strong+ when matched through the +unique+ fact, +:weak+ when matched
      # by the size/modification-time heuristic.
      def strong?
        @confidence == :strong
      end

      def weak?
        @confidence == :weak
      end

      # +:confirmed+ when the new listing is complete, and +:pending+ when the
      # new listing is only partial.  A pending rename must be re-checked
      # before it can be trusted.
      def confirmed?
        @status == :confirmed
      end

      def pending?
        @status == :pending
      end

      # The size or modification time differs between the old and the new
      # entry.  The object identity matches, but its contents changed, so a
      # mirror must keep (or redo) its existing download plan instead of
      # reusing the previously synced bytes.
      def content_changed?
        old_facts = @old_entry.facts
        new_facts = @new_entry.facts
        return old_facts["size"] != new_facts["size"] ||
               old_facts["modify"] != new_facts["modify"]
      end

      # +true+ when the local copy can safely be reused (only the path moved).
      def reuse_local_copy?
        !content_changed?
      end
    end

    #
    # Describes a +unique+ fact that more than one path claims in the same
    # listing, so no one-to-one rename can be derived from it.
    #
    class Ambiguity
      attr_reader :unique, :old_entries, :new_entries

      def initialize(unique, old_entries, new_entries)
        @unique = unique
        @old_entries = old_entries
        @new_entries = new_entries
      end
    end

    #
    # The outcome of comparing two snapshots.  The input snapshot members are
    # always left untouched and remain usable as-is.
    #
    class Result
      attr_reader :renames, :pending_renames, :ambiguities,
                  :additions, :deletions, :unconfirmed_removals,
                  :unchanged, :modified, :old_snapshot, :new_snapshot

      def initialize(old_snapshot, new_snapshot)
        @old_snapshot = old_snapshot
        @new_snapshot = new_snapshot
        @renames = []
        @pending_renames = []
        @ambiguities = []
        @additions = []
        @deletions = []
        @unconfirmed_removals = []
        @unchanged = []
        @modified = []
      end

      # Every rename (confirmed and pending).
      def all_renames
        @renames + @pending_renames
      end

      # The new entries that still have to be downloaded: genuine additions and
      # every object whose contents changed.
      def entries_to_download
        downloads = @additions.dup
        @modified.each { |_old_entry, new_entry| downloads << new_entry }
        all_renames.each do |rename|
          downloads << rename.new_entry if rename.content_changed?
        end
        return downloads
      end
    end

    STRONG_BASIS = "same unique fact within one server generation"
    private_constant :STRONG_BASIS

    WEAK_BASIS = "same type, size, and modify time (weak heuristic)"
    private_constant :WEAK_BASIS

    #
    # Compares +old_snapshot+ with +new_snapshot+ and returns a Result.
    #
    def self.diff(old_snapshot, new_snapshot)
      new(old_snapshot, new_snapshot).build
    end

    def initialize(old_snapshot, new_snapshot)
      @old_snapshot = old_snapshot
      @new_snapshot = new_snapshot
      @result = Result.new(old_snapshot, new_snapshot)
      @remaining_old = old_snapshot.file_entries.dup
      @remaining_new = new_snapshot.file_entries.dup
    end

    def build
      ambiguous_keys = detect_ambiguities
      pair_by_unique(ambiguous_keys)
      pair_by_pathname
      pair_by_weak_identity
      classify_remainders
      return @result
    end

    private

    # Records +unique+ values shared by two or more paths in the same listing
    # (same generation only).  Ambiguous identifiers are excluded from unique
    # based pairing.
    def detect_ambiguities
      ambiguous = {}
      if same_generation?
        ambiguous.merge!(duplicate_keys(@old_snapshot)) { |_key, a, b| a + b }
        ambiguous.merge!(duplicate_keys(@new_snapshot)) { |_key, a, b| a + b }
      end
      ambiguous.each_key do |key|
        @result.ambiguities <<
          Ambiguity.new(key,
                        @old_snapshot.file_entries.select { |entry|
                          entry.unique == key
                        },
                        @new_snapshot.file_entries.select { |entry|
                          entry.unique == key
                        })
      end
      return ambiguous
    end

    def duplicate_keys(snapshot)
      snapshot.file_entries
        .select { |entry| entry.unique }
        .group_by(&:unique)
        .select { |_unique, entries| entries.size > 1 }
    end

    def same_generation?
      @old_snapshot.generation != nil &&
        @old_snapshot.generation == @new_snapshot.generation
    end

    # Strong matching: identical +unique+ facts inside one generation.
    def pair_by_unique(ambiguous_keys)
      return unless same_generation?

      @remaining_new.dup.each do |new_entry|
        unique = new_entry.unique
        next if unique.nil? || ambiguous_keys.key?(unique)
        old_entry = @remaining_old.find do |candidate|
          candidate.unique == unique
        end
        next unless old_entry

        @remaining_old.delete(old_entry)
        @remaining_new.delete(new_entry)
        if old_entry.pathname == new_entry.pathname
          classify_same_path(old_entry, new_entry)
        else
          record_rename(old_entry, new_entry, :strong, STRONG_BASIS)
        end
      end
    end

    # Entries that kept their path cannot be renames; classify them as
    # unchanged or modified based on size and modification time.
    def pair_by_pathname
      @remaining_new.dup.each do |new_entry|
        old_entry = @remaining_old.find do |candidate|
          candidate.pathname == new_entry.pathname
        end
        next unless old_entry

        @remaining_old.delete(old_entry)
        @remaining_new.delete(new_entry)
        classify_same_path(old_entry, new_entry)
      end
    end

    def classify_same_path(old_entry, new_entry)
      if same_content?(old_entry, new_entry)
        @result.unchanged << [old_entry, new_entry]
      else
        @result.modified << [old_entry, new_entry]
      end
    end

    # Weak matching: no usable unique identity, equal type/size/modify time,
    # and a strict one-to-one correspondence.
    def pair_by_weak_identity
      return if @remaining_old.empty? || @remaining_new.empty?

      @remaining_new.dup.each do |new_entry|
        matches = @remaining_old.select do |old_entry|
          weak_match?(old_entry, new_entry)
        end
        next unless matches.size == 1

        old_entry = matches.first
        # Ensure the pairing is one-to-one in the other direction too.
        reciprocal = @remaining_new.count do |candidate|
          weak_match?(old_entry, candidate)
        end
        next unless reciprocal == 1

        @remaining_old.delete(old_entry)
        @remaining_new.delete(new_entry)
        if old_entry.pathname == new_entry.pathname
          classify_same_path(old_entry, new_entry)
        else
          record_rename(old_entry, new_entry, :weak, WEAK_BASIS)
        end
      end
    end

    def weak_match?(old_entry, new_entry)
      return false unless comparable_without_unique?(old_entry, new_entry)
      return same_content?(old_entry, new_entry)
    end

    # A weak match is only allowed inside one generation where neither side
    # carries a usable unique fact.  A present unique fact (even a conflicting
    # one) forbids guessing, and different generations cannot be linked at all,
    # because unique values may be reused for unrelated objects.
    def comparable_without_unique?(old_entry, new_entry)
      return same_generation? &&
             old_entry.unique.nil? &&
             new_entry.unique.nil?
    end

    def same_content?(old_entry, new_entry)
      old_entry.facts["size"] == new_entry.facts["size"] &&
        old_entry.facts["modify"] == new_entry.facts["modify"]
    end

    def record_rename(old_entry, new_entry, confidence, basis)
      status = @new_snapshot.complete? ? :confirmed : :pending
      rename = Rename.new(old_entry, new_entry, confidence, basis, status)
      if rename.confirmed?
        @result.renames << rename
      else
        @result.pending_renames << rename
      end
    end

    def classify_remainders
      @remaining_new.each do |new_entry|
        @result.additions << new_entry
      end
      @remaining_old.each do |old_entry|
        if @new_snapshot.complete?
          @result.deletions << old_entry
        else
          # The listing may simply have been truncated, so the object must not
          # be reported as deleted.
          @result.unconfirmed_removals << old_entry
        end
      end
    end
  end
end
