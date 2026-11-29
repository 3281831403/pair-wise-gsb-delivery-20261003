# frozen_string_literal: true
# 对照探针：Down::ChunkedIO#readpartial vs #read
# 源块: "ab", 空块 "", "cde", "fg"；先各读 1 字节，再分别 readpartial(3) / read(3)。
$LOAD_PATH.unshift File.expand_path("../lib", __dir__)
require "down/chunked_io"

SOURCE = ["ab", "", "cde", "fg"].freeze

def build(events)
  chunks = Enumerator.new do |y|
    SOURCE.each_with_index do |chunk, i|
      events << "##{i}=#{chunk.inspect}"
      y << chunk
    end
    events << "<done>"
  end
  Down::ChunkedIO.new(chunks: chunks) # 下载器场景：默认 rewindable: true（tempfile store）
end

def emit(events, io, title, rows)
  puts "== #{title} =="
  puts format("  %-14s %-10s %-26s %s", "调用", "返回", "本次后已拉取/枚举", "状态")
  rows.each do |r|
    puts format("  %-14s %-10s %-26s %s", r[:call], r[:ret], r[:pulled], r[:note])
  end
  puts
end

def state(io)
  stored = io.instance_variable_get(:@stored_bytes)
  nex    = io.instance_variable_get(:@next_chunk)
  nex    = "(耗尽)" unless nex.is_a?(String)
  "pos=#{io.pos} store=#{stored}B 预取=#{nex}"
end

def run(second)
  events = []
  io     = build(events)
  rows   = []
  idx    = ->(from) { events[from..].reject { |e| e == "<done>" }.then { |s| s.empty? ? "无" : s.join(" ") } }

  m0 = events.size
  rows << {call: "read(1)", ret: io.read(1).inspect, pulled: idx[m0], note: state(io)}

  mark = events.size
  begin
    data = (second == :readpartial ? io.readpartial(3) : io.read(3))
    ret  = data.nil? ? "nil(EOF)" : "#{data.inspect}(#{data.bytesize}B)"
    rows << {call: "#{second}(3)", ret: ret, pulled: idx[mark], note: state(io)}
  rescue EOFError
    rows << {call: "#{second}(3)", ret: "EOFError", pulled: idx[mark], note: state(io)}
  end

  mark = events.size
  rows << {call: "read(剩余)", ret: "#{io.read.inspect}", pulled: idx[mark], note: state(io)}

  title = second == :readpartial ? "IO-A  readpartial(3)" : "IO-B  read(3)"
  puts "== #{title} =="
  rows.each do |r|
    puts "  #{r[:call].ljust(14)} => #{r[:ret].ljust(10)} | 新拉块: #{r[:pulled].ljust(22)} | #{r[:note]}"
  end
  puts "  全程枚举: #{events.join(' ')}"
  puts
  rows
end

run(:readpartial)
run(:read)
