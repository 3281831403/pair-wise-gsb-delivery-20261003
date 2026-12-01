#!/usr/bin/env ruby
# frozen_string_literal: true

# Local executable comparison for the delayed-persistence question:
#
#   Can a delayed flow save a Shrine::UploadedFile as its attachment JSON and
#   restore it later when two references share the same (storage, id), one has
#   cached metadata + an open old stream, and the other is deserialized only
#   after the target at that id has been replaced?
#
# Rules followed by this diagnostic:
#   * Only current public Shrine entry points are used
#       Shrine.storages, Shrine.new(key), Shrine#upload(location:),
#       UploadedFile#to_json, Shrine.uploaded_file(json_string),
#       UploadedFile#open/#read/#rewind/#close/#exists?/#metadata/#size/#url
#   * Shrine source and storage version behaviour are untouched; the real
#     round uses Shrine::Storage::FileSystem with its default behaviour.
#   * The SwapStorage class below is an in-script local stand-in (test double)
#     used only to make the read-boundary content swap deterministic and to
#     record the exact storage/stream call order.
#
# Run from the repository root:
#   ruby -Ilib diagnostics/delayed_persistence.rb
#
# The full transcript is also written to diagnostics/work/transcript.txt.

require "fileutils"
require "digest"
require "json"
require "logger"
require "stringio"

ROOT = File.expand_path("..", __dir__)
LIB_DIR = File.join(ROOT, "lib")
$LOAD_PATH.unshift(LIB_DIR) unless $LOAD_PATH.include?(LIB_DIR)

require "shrine"
require "shrine/storage/file_system"

WORK_DIR = File.join(__dir__, "work")
FileUtils.rm_rf(WORK_DIR)
FileUtils.mkdir_p(WORK_DIR)

TRANSCRIPT_PATH = File.join(WORK_DIR, "transcript.txt")
TRANSCRIPT = File.open(TRANSCRIPT_PATH, "w:UTF-8")

def emit(message = "")
  puts message
  TRANSCRIPT.puts(message)
end

def banner(title)
  emit
  emit "=" * 84
  emit title
  emit "=" * 84
end

def step(message)
  emit "  -> #{message}"
end

def kv(key, value)
  emit format("     %-34s %s", key, value)
end

def sha256(bytes)
  Digest::SHA256.hexdigest(bytes)
end

def tag(bytes)
  bytes = bytes.to_s
  "#{bytes.inspect} | #{bytes.bytesize} bytes | sha256=#{sha256(bytes)[0, 16]}"
end

# StringIO source that also reports a filename, so core metadata extraction
# records a real "filename" the way an uploaded attachment would.
def source_io(content, filename)
  io = StringIO.new(content)
  io.define_singleton_method(:original_filename) { filename }
  io
end

# Route Shrine's own logger (e.g. the content-type warning) to a file so the
# transcript stays the single, complete record of the diagnostic run.
Shrine.logger = Logger.new(File.join(WORK_DIR, "shrine-log.txt"))
Shrine.logger.formatter = ->(_severity, _time, _progname, message) { "#{message}\n" }

# ---------------------------------------------------------------------------
# Local stand-in storage: an in-memory Shrine storage double with an event
# log and explicit content-swap controls.
#
# A SwapBuffer is the mutable backing object. A stream opened on an id keeps
# the buffer it received at #open time:
#   * swap_content! mutates the current buffer in place (models truncate and
#     rewrite at the same path, like FileSystem#upload).
#   * delete + upload creates a brand-new SwapBuffer (models remove/recreate,
#     POSIX unlink+create or a same-key object-store PUT).
# ---------------------------------------------------------------------------
class SwapBuffer
  attr_accessor :content

  def initialize(content)
    @content = content.dup
  end

  def byte_size
    @content.bytesize
  end
end

class SwapStream
  def initialize(buffer, id, events)
    @buffer = buffer
    @id = id
    @events = events
    @pos = 0
    @closed = false
  end

  def read(length = nil)
    raise IOError, "closed stream" if @closed
    data = @buffer.content
    if length.nil?
      chunk = data[@pos..].to_s
      @pos = data.bytesize
    else
      chunk = data[@pos, length].to_s
      @pos += chunk.bytesize
    end
    @events << format(
      "        stream.read id=%-18s requested=%-4s chunk=%s(%dB) pos_now=%d buffer_size_now=%d",
      @id, length.nil? ? "all" : length, chunk.inspect, chunk.bytesize, @pos, @buffer.byte_size
    )
    chunk
  end

  def eof?
    @pos >= @buffer.byte_size
  end

  def rewind
    @pos = 0
  end

  def size
    @buffer.byte_size
  end

  def close
    @closed = true
  end

  def closed?
    @closed
  end
end

class SwapStorage
  attr_reader :events

  def initialize
    @buffers = {}
    @events = []
  end

  def upload(io, id, **_options)
    data = io.read.to_s
    @buffers[id] = SwapBuffer.new(data)
    @events << format("  call SwapStorage#upload        id=%-20s stored=%s(%dB)", id, data.inspect, data.bytesize)
    data.bytesize
  end

  def open(id, **_options)
    buffer = @buffers.fetch(id) do
      @events << format("  call SwapStorage#open          id=%-20s -> no buffer, raising Shrine::FileNotFound", id)
      raise Shrine::FileNotFound, "file #{id.inspect} not found on storage"
    end
    @events << format("  call SwapStorage#open          id=%-20s buffer_bytes=%d", id, buffer.byte_size)
    SwapStream.new(buffer, id, @events)
  end

  def exists?(id)
    @buffers.key?(id)
  end

  def delete(id)
    existed = @buffers.delete(id)
    @events << format("  call SwapStorage#delete        id=%-20s existed=%s", id, !existed.nil?)
    nil
  end

  def swap_content!(id, content)
    @buffers[id].content = content.dup
    @events << format("  call SwapStorage#swap_content! id=%-20s now=%s(%dB) [same buffer object]", id, content.inspect, content.bytesize)
  end

  def url(id, **)
    "swap://#{id}"
  end
end

emit "Shrine #{Shrine.version} (loaded from #{LIB_DIR})"
emit "Ruby #{RUBY_VERSION} (#{RUBY_PLATFORM})"
emit "Working directory for artifacts: #{WORK_DIR}"
emit "This script never edits Shrine sources and never enables/changes storage versioning."

OLD_BYTES = "abc"
NEW_BYTES = "xyzxyz"

# ===========================================================================
# ROUND 1 - real FileSystem storage: upload abc, keep the three witnesses,
# then overwrite the SAME id in place with xyzxyz.
# ===========================================================================
banner "ROUND 1 | FileSystem in-place same-ID replacement: abc -> xyzxyz"

fs1_root = File.join(WORK_DIR, "round1", "public")
fs1 = Shrine::Storage::FileSystem.new(fs1_root, prefix: "store", clean: true)
Shrine.storages[:diag_fs1] = fs1
uploader1 = Shrine.new(:diag_fs1)
ID1 = "delayed-persistence/shared-id.bin"
path1 = fs1.path(ID1)

step "upload '#{OLD_BYTES}' with location: #{ID1} (public Shrine#upload entry)"
old1 = uploader1.upload(source_io(OLD_BYTES, "old-abc.txt"), location: ID1)
saved_json_1 = old1.to_json

emit
emit "[Carrier A] construction-time attributes - what the UploadedFile object itself holds"
kv("old1.inspect", old1.inspect)
kv("class", old1.class.name)
kv("id", old1.id.inspect)
kv("storage_key", old1.storage_key.inspect)
kv("metadata (extracted at upload)", JSON.generate(old1.metadata))
kv("old1.size (no stream yet -> metadata)", old1.size.inspect)
kv("old1.data", JSON.generate(old1.data))
kv("attachment serialized value (to_json)", saved_json_1)
kv("serialized value sha256", sha256(saved_json_1))
kv("storage path on disk", path1.to_s)
kv("disk content right after upload", tag(File.binread(path1.to_s)))
kv("fs1.exists?(id)", fs1.exists?(ID1).inspect)
kv("old1.url", old1.url.inspect)

emit
emit "[Carrier B] same-process read stream - open once and read exactly one byte"
opener1 = old1.open
first_byte_1 = opener1.read(1)
kv("opener class", opener1.class.name)
kv("opener.path", opener1.path.inspect)
kv("opener.read(1)", tag(first_byte_1))
kv("opener.pos after one byte", opener1.pos.inspect)
kv("opener.size (fstat)", opener1.size.inspect)
kv("old1.opened?", old1.opened?.inspect)
kv("old1.to_io == opener1", (old1.to_io == opener1).inspect)

emit
emit "[Carrier C] description-only reference - restore the saved JSON BEFORE the swap"
desc1 = Shrine.uploaded_file(saved_json_1)
kv("Shrine.uploaded_file(json) class", desc1.class.name)
kv("distinct object from old1", (desc1.object_id != old1.object_id).inspect)
kv("desc1.id / storage_key", "#{desc1.id.inspect} / #{desc1.storage_key.inspect}")
kv("desc1.metadata", JSON.generate(desc1.metadata))
kv("desc1.opened? (no IO ever opened)", desc1.opened?.inspect)
kv("desc1 == old1 (Shrine identity is id+storage)", (desc1 == old1).inspect)
kv("desc1.url", desc1.url.inspect)

emit
step "REPLACE: upload '#{NEW_BYTES}' with the SAME location: #{ID1}"
new1 = uploader1.upload(source_io(NEW_BYTES, "new-xyzxyz.txt"), location: ID1)
kv("replacement object inspect", new1.inspect)
kv("new1.metadata (new extraction)", JSON.generate(new1.metadata))
kv("new1.to_json", new1.to_json)
kv("disk content after replacement", tag(File.binread(path1.to_s)))
kv("disk File.size", File.size(path1.to_s).inspect)
kv("old1.metadata after swap (cached)", JSON.generate(old1.metadata))
kv("desc1.metadata after swap (cached)", JSON.generate(desc1.metadata))
kv("the preserved saved JSON is byte-identical", (old1.to_json == saved_json_1).inspect)
kv("new1 == old1 despite different bytes/metadata", (new1 == old1).inspect)
kv("new1.url == old1.url", (new1.url == old1.url).inspect)

emit
emit "[Check 1] opener continues reading the SAME open stream after the replacement"
tail1 = opener1.read
kv("opener.read (remaining, no length)", tag(tail1))
kv("opener.pos after read", opener1.pos.inspect)
kv("opener.size (live fstat on handle)", opener1.size.inspect)
kv("stitched bytes if app concatenates prefix+tail", tag(first_byte_1 + tail1))
opener1.rewind
rewound1 = opener1.read
kv("opener.rewind then opener.read", tag(rewound1))
kv("old1.size while its stream is open (live IO size)", old1.size.inspect)
kv("old1.metadata['size'] (construction cache)", old1.metadata["size"].inspect)

emit
emit "[Check 2] reopen the OLD description-only reference through the public #open entry"
desc1.open do |io|
  data = io.read
  kv("freshly opened io class", io.class.name)
  kv("desc1.open { |io| io.read }", tag(data))
  kv("desc1.size INSIDE open block (delegates to live IO)", desc1.size.inspect)
  kv("desc1.metadata['size'] INSIDE block (still cached)", desc1.metadata["size"].inspect)
end
kv("desc1.opened? after block (auto-closed)", desc1.opened?.inspect)
kv("desc1.size AFTER block (falls back to metadata)", desc1.size.inspect)
kv("desc1.metadata after reopen (never refreshed)", JSON.generate(desc1.metadata))

emit
emit "[Check 3] the NEW reference returned by the replacement upload"
new1_read = new1.open { |io| io.read }
kv("new1.open { |io| io.read }", tag(new1_read))
kv("new1.size (metadata of new upload)", new1.size.inspect)
kv("new1.metadata", JSON.generate(new1.metadata))
kv("read bytes equal current disk bytes", (new1_read == File.binread(path1.to_s)).inspect)
kv("new1.url (same URL as old reference)", new1.url.inspect)

emit
emit "[Check 4] DELAYED RESOLVE: parse the preserved abc JSON only AFTER the target changed"
delayed1 = Shrine.uploaded_file(saved_json_1)
kv("delayed restored object", delayed1.inspect)
kv("delayed1.metadata (abc-era snapshot)", JSON.generate(delayed1.metadata))
kv("delayed1.size before opening (metadata value)", delayed1.size.inspect)
delayed1_full = delayed1.open { |io| io.read }
kv("delayed1.open full read", tag(delayed1_full))
kv("cached metadata size vs actual read length", "#{delayed1.metadata["size"]} vs #{delayed1_full.bytesize}")
stale_prefix1 = delayed1.open { |io| io.read(delayed1.metadata["size"].to_i) }
kv("app-style read(metadata['size']=#{delayed1.metadata["size"]})", tag(stale_prefix1))
kv("stale-length read has expected length?", (stale_prefix1.bytesize == delayed1.metadata["size"]).inspect)
kv("sha(stale 3 bytes) == sha256('abc')?", (sha256(stale_prefix1) == sha256(OLD_BYTES)).inspect)
kv("sha(full delayed read) == sha256('abc')?", (sha256(delayed1_full) == sha256(OLD_BYTES)).inspect)
kv("sha(full delayed read) == sha256('xyzxyz')?", (sha256(delayed1_full) == sha256(NEW_BYTES)).inspect)
old1.close

# ---------------------------------------------------------------------------
# ROUND 1b - retry / reopen semantics on already-existing references.
# ---------------------------------------------------------------------------
banner "ROUND 1b | application retry / reopen effects on existing references (same process)"

retry1 = Shrine.uploaded_file(saved_json_1)
read_a = retry1.read(3)
read_b = retry1.read
kv("retry_ref.read(3) (memoized @io, first use)", tag(read_a))
kv("retry_ref.read again (same cached stream)", tag(read_b))
retry1.rewind
read_c = retry1.read
kv("retry_ref.rewind + read (same handle, re-reads current file)", tag(read_c))

io_a = retry1.open
id_a = io_a.object_id
io_a.read(1)
io_b = retry1.open
id_b = io_b.object_id
kv("first no-block open IO object_id", id_a.to_s)
kv("second no-block open IO object_id", id_b.to_s)
kv("UploadedFile#open creates a fresh stream", (id_a != id_b).inspect)
kv("previous IO closed by the second #open", io_a.closed?.inspect)
kv("fresh stream full read", tag(io_b.read))
retry1.close
emit "     Note: UploadedFile#read uses a memoized @io and never re-opens;"
emit "           UploadedFile#open always calls storage.open(id) again and replaces @io."

# ===========================================================================
# ROUND 2A - real FileSystem: remove the old object only, then recreate the
# same id. Records the Windows open-handle behaviour and a delete-gap failure.
# ===========================================================================
banner "ROUND 2A | FileSystem remove-old-then-recreate (same id), real OS file handles"

fs2_root = File.join(WORK_DIR, "round2", "public")
fs2 = Shrine::Storage::FileSystem.new(fs2_root, prefix: "store", clean: true)
Shrine.storages[:diag_fs2] = fs2
uploader2 = Shrine.new(:diag_fs2)
ID2 = "round2/asset.bin"
path2 = fs2.path(ID2)

old2 = uploader2.upload(source_io(OLD_BYTES, "round2-old.txt"), location: ID2)
json2 = old2.to_json
desc2 = Shrine.uploaded_file(json2)
opener2 = old2.open
first_byte_2 = opener2.read(1)
kv("uploaded", "#{OLD_BYTES} at #{ID2}")
kv("opener.read(1)", tag(first_byte_2))
kv("opener pos/size", "#{opener2.pos} / #{opener2.size}")
kv("fs2.exists?(id) before removal", fs2.exists?(ID2).inspect)

step "attempt fs2.delete(#{ID2}) while the one-byte stream is still open"
begin
  fs2.delete(ID2)
  kv("delete while open result", "OK, exists=#{fs2.exists?(ID2)}")
rescue => e
  kv("delete while open RAISED", "#{e.class}: #{e.message}")
end
kv("opener continues after the delete attempt; read rest", tag(opener2.read))
kv("opener pos/size", "#{opener2.pos} / #{opener2.size}")

step "application closes the existing reference (UploadedFile#close) and retries delete"
old2.close
begin
  fs2.delete(ID2)
  kv("retry delete after close", "OK")
rescue => e
  kv("retry delete after close RAISED", "#{e.class}: #{e.message}")
end
kv("fs2.exists?(id) after delete", fs2.exists?(ID2).inspect)
kv("disk path exists?", File.exist?(path2.to_s).inspect)
kv("empty nested dir removed by FileSystem clean? (true = gone)", (!File.exist?(File.join(fs2_root, "store", "round2"))).inspect)

gap2 = Shrine.uploaded_file(json2)
kv("gap reference exists? (public #exists?)", gap2.exists?.inspect)
begin
  gap2.open { |io| io.read }
  kv("read during delete gap", "UNEXPECTED SUCCESS")
rescue Shrine::FileNotFound => e
  kv("read during delete gap raised", "Shrine::FileNotFound: #{e.message}")
rescue => e
  kv("read during delete gap raised", "#{e.class}: #{e.message}")
end

step "recreate same id with #{NEW_BYTES} through public upload(location:)"
new2 = uploader2.upload(source_io(NEW_BYTES, "round2-new.txt"), location: ID2)
kv("recreated disk content", tag(File.binread(path2.to_s)))
kv("new2.metadata", JSON.generate(new2.metadata))

step "application retries the SAME gap reference after recreate (same object, no re-save)"
retry_gap2_read = gap2.open { |io| io.read }
kv("gap2 retry #open read", tag(retry_gap2_read))
kv("gap2.metadata after retry (stale)", JSON.generate(gap2.metadata))
kv("gap2.size after retry (metadata fallback once closed)", gap2.size.inspect)
desc2_read = desc2.open { |io| io.read }
kv("desc2 description-only reference reopen", tag(desc2_read))
old2_read = old2.open { |io| io.read }
kv("old2 original T0 reference reopen", tag(old2_read))
kv("old2.metadata after reopen (stale)", JSON.generate(old2.metadata))

# ===========================================================================
# ROUND 2B - local stand-in: swap content between one successful read and
# the next, with a full call trace; also delete+recreate buffer pinning.
# ===========================================================================
banner "ROUND 2B | local SwapStorage stand-in: swap between successful reads"

swap = SwapStorage.new
Shrine.storages[:diag_swap] = swap
uploader_swap = Shrine.new(:diag_swap)

SW_READ_ID = "swap/read-boundary"
sw_old = uploader_swap.upload(source_io(OLD_BYTES, "swap-old.txt"), location: SW_READ_ID)
sw_json = sw_old.to_json
sw_ref = Shrine.uploaded_file(sw_json)
kv("stand-in storage key", ":diag_swap (SwapStorage, defined in this script)")
first_swap_read = sw_ref.open { |io| io.read }
kv("read #1 on restored reference BEFORE swap", tag(first_swap_read))
step "swap.swap_content!(#{SW_READ_ID}, '#{NEW_BYTES}') between read #1 and read #2"
swap.swap_content!(SW_READ_ID, NEW_BYTES)
second_swap_read = sw_ref.open { |io| io.read }
kv("read #2 via reopen of the SAME reference", tag(second_swap_read))
kv("sw_ref.metadata after swap (cached)", JSON.generate(sw_ref.metadata))
kv("preserved sw_json still equals original serialization", (sw_old.to_json == sw_json).inspect)

SW_STREAM_ID = "swap/stream-stitch"
sw_stream_ref = uploader_swap.upload(source_io(OLD_BYTES, "swap-stream.txt"), location: SW_STREAM_ID)
live_stream = sw_stream_ref.open
stream_first = live_stream.read(1)
kv("long-lived stream read(1) before swap", tag(stream_first))
swap.swap_content!(SW_STREAM_ID, NEW_BYTES)
stream_tail = live_stream.read
kv("same stream next read after swap (position 1 into mutated buffer)", tag(stream_tail))
kv("live_stream.size after swap", live_stream.size.inspect)
live_stream.rewind
kv("same stream rewind + read", tag(live_stream.read))
live_stream.close

SW_PIN_ID = "swap/recreate-pin"
sw_pin_ref = uploader_swap.upload(source_io(OLD_BYTES, "swap-pin.txt"), location: SW_PIN_ID)
pinned_stream = sw_pin_ref.open
pinned_first = pinned_stream.read(1)
kv("pinned stream read(1) before removal", tag(pinned_first))
step "swap.delete(#{SW_PIN_ID}) - remove the old object only"
swap.delete(SW_PIN_ID)
gap_swap = Shrine.uploaded_file(sw_pin_ref.to_json)
begin
  gap_swap.open { |io| io.read }
  kv("restored reference read during stand-in gap", "UNEXPECTED SUCCESS")
rescue Shrine::FileNotFound => e
  kv("restored reference read during gap raised", "Shrine::FileNotFound: #{e.message}")
end
step "recreate same id with '#{NEW_BYTES}' through public upload(location:)"
uploader_swap.upload(source_io(NEW_BYTES, "swap-pin-new.txt"), location: SW_PIN_ID)
pinned_tail_read = pinned_stream.read
kv("pinned old-buffer stream continues from pos 1", tag(pinned_tail_read))
kv("pinned_stream.size (still the OLD buffer)", pinned_stream.size.inspect)
pinned_stream.close
pin_fresh = sw_pin_ref.open { |io| io.read }
kv("fresh reopen of original reference after recreate", tag(pin_fresh))
gap_swap_retry = gap_swap.open { |io| io.read }
kv("retry SAME gap reference after recreate", tag(gap_swap_retry))
kv("gap_swap.metadata after retry (stale)", JSON.generate(gap_swap.metadata))

banner "ROUND 2B CALL TRACE | every storage/stream call recorded by the stand-in"
swap.events.each { |event_line| emit event_line }

# ===========================================================================
# BONUS - the official optional refresh_metadata plugin, used only to show
# the sanctioned cache-refresh entry point catching the metadata drift.
# Storage version behaviour is not touched.
# ===========================================================================
banner "BONUS | official refresh_metadata plugin on the stale restored reference"

require "shrine/plugins/refresh_metadata"
Shrine.plugin(:refresh_metadata)
refresh_ref = Shrine.uploaded_file(saved_json_1)
metadata_before_refresh = refresh_ref.metadata.dup
refresh_ref.refresh_metadata!
kv("metadata before refresh_metadata!", JSON.generate(metadata_before_refresh))
kv("metadata after refresh_metadata!", JSON.generate(refresh_ref.metadata))
kv("read after refresh", tag(refresh_ref.open { |io| io.read }))
emit "     (refresh re-extracts size from the live stream; filename stays the old"
emit "      cached name and no content hash/version is verified by core metadata.)"

# ===========================================================================
# Final carrier matrix, filled with this run's actual values.
# ===========================================================================
banner "FINAL MATRIX | what each carrier records and whether it reveals the same-ID swap"

matrix = [
  ["Construction attributes",
   "id + storage_key + metadata snapshot (filename/size/mime) at upload",
   "old1.metadata stays #{JSON.generate(old1.metadata)} after replacement",
   "No - stale until refreshed"],
  ["Serialized attachment JSON",
   "The exact string persisted to the column/queue; contains identity+description, no bytes/checksum/version",
   "saved JSON unchanged; delayed restore metadata size=#{delayed1.metadata["size"]}",
   "No by itself - restore resolves the CURRENT object"],
  ["Same-process open stream (1 byte read)",
   "A live IO handle + its position; reads bytes on demand from storage",
   "in-place overwrite: next read=#{tag(tail1)}; rewind read=#{tag(rewound1)}",
   "Yes via bytes/handle size, but a prefix-only consumer can miss the stitch"],
  ["Reopened object (#open / retry)",
   "A brand-new storage.open stream on the same reference; cached metadata untouched",
   "desc1 reopen=#{tag(desc1_open_data = desc1.open { |io| io.read })}",
   "Yes - fresh full bytes expose #{NEW_BYTES} (#{NEW_BYTES.bytesize}B) vs cached #{OLD_BYTES} (#{OLD_BYTES.bytesize}B)"],
  ["New replacement reference",
   "Fresh upload metadata and bytes for the same id",
   "new1.metadata size=#{new1.metadata["size"]}; read=#{tag(new1_read)}",
   "Yes - new metadata + bytes disagree with the saved snapshot"],
  ["Delete-gap retry on existing ref",
   "Failed #open raised Shrine::FileNotFound; same object retried after recreate",
   "gap2 retry=#{tag(retry_gap2_read)} (metadata still size #{gap2.metadata["size"]})",
   "Yes on retry bytes; the reference/serialization never needed updating"],
  ["Stand-in pinned stream across recreate",
   "Stream keeps the buffer it opened; delete+recreate makes a new buffer",
   "pinned tail after recreate=#{tag(pinned_tail_read)} (handle size #{pinned_stream.size})",
   "Old stream keeps old bytes; only a fresh reopen sees the recreation"],
]

matrix.each do |carrier, records, observed, detects|
  emit "  * #{carrier}"
  emit "      records : #{records}"
  emit "      observed: #{observed}"
  emit "      verdict : #{detects}"
end

banner "CONCLUSION"
emit "  1. Shrine serialization/restore is a faithful reference round-trip for"
emit "     (storage, id) plus the upload-time metadata description. It does NOT"
emit "     capture file bytes, checksums, etags or object versions."
emit "  2. When two references share storage+id and the object is replaced at that"
emit "     key, the old cached attributes, the serialized value, UploadedFile#=="
emit "     and #exists?/#url all keep looking consistent with '#{OLD_BYTES}'."
emit "  3. The swap is observable only through actual data-path calls: a fresh full"
emit "     read yields #{NEW_BYTES} (#{NEW_BYTES.bytesize} bytes) instead of #{OLD_BYTES} (#{OLD_BYTES.bytesize});"
emit "     the replacement upload's metadata size=6 also disagrees with cached size=3."
emit "  4. A long-lived stream behaves by replacement mechanism: in-place overwrite"
emit "     lets the same handle read new bytes at its old offset (stitch risk);"
emit "     delete+recreate pins an already-open stream to the old object on"
emit "     POSIX/stand-in semantics, and on Windows an open handle blocks delete"
emit "     with Errno::EACCES until the reference is closed."
emit "  5. Application retry/reopen matters: UploadedFile#open always re-opens;"
emit "     UploadedFile#read reuses the memoized @io. Retrying #open on the same"
emit "     restored reference after a delete gap transparently picks up the"
emit "     recreated object, while its cached metadata stays stale unless the"
emit "     optional refresh_metadata plugin is used."
emit
emit "Transcript saved to: #{TRANSCRIPT_PATH}"
emit "DIAGNOSTIC_DONE"

TRANSCRIPT.close
