#!/usr/bin/env ruby
#
# delayed_job 失败路径诊断探针
#
# 目的：值班只看到一个 failure 事件时，区分下面两种终态：
#   A. 正文（payload#perform）耗尽重试，第 max_attempts 次失败后进入终态；
#   B. payload 连反序列化都没成功（handler 指向本地加载不到的类），第一次执行即终态。
#
# 运行方式（不需要 bundler，只需要 ruby + activesupport）：
#   ruby spec/diagnostic/failure_path_probe.rb
#
# 探针跑三轮，每轮都从"空队列 + 固定时钟"重新开始，因此可以反复运行：
#   round 1  destroy_failed_jobs = true
#   round 2  destroy_failed_jobs = false
#   round 3  对照组：失载作业优先级更高，用来暴露 work_off 的批次截断
#
# 探针只走公开入口，不修改 lib/ 下任何实现：
#   Delayed::Job.enqueue          正常入队
#   Delayed::Worker#work_off      正常租用 + 执行 + 生命周期事件
#   Delayed::Job.find_available   reserve 使用的只读候选谓词（观察"能不能再租"）
# 时钟用 ActiveSupport::Testing::TimeHelpers 固定，输出可重复、可 diff。
# 后端使用仓库自带的内存测试后端（spec/delayed/{backend,serialization}/test.rb）。

root = File.expand_path('../..', File.dirname(__FILE__))
$LOAD_PATH.unshift File.join(root, 'lib')
$LOAD_PATH.unshift File.join(root, 'spec')

require 'stringio'
require 'logger'
require 'active_support'
require 'active_support/core_ext/time'
require 'active_support/testing/time_helpers'
require 'delayed_job'

module FailurePathProbe
  T0 = Time.utc(2026, 12, 1, 0, 0, 0)
  PASS1_AT = T0 + 30 # 第一批 worker 执行时刻
  BACKOFF = 6        # 默认 reschedule_at：attempts(1)**4 + 5 = 6 秒
  PASS2_AT = PASS1_AT + BACKOFF

  # 普通作业：payload 能正常反序列化，正文每次执行都抛错，所以会被重试到 max_attempts。
  class AlwaysRaisingBody
    class << self
      attr_accessor :runs
    end
    self.runs = 0

    def perform
      self.class.runs += 1
      raise "正文第 #{self.class.runs} 次执行仍然抛错"
    end

    def max_attempts
      2
    end
  end

  # 失载作业用到的类：先真实定义、经正常 enqueue 写进 handler，再 remove_const，
  # 模拟"部署后 handler 仍指向一个本进程加载不到的类"。
  module RetiredClass
    NAME = :RetiredDeployJob

    def self.install
      remove
      FailurePathProbe.const_set(NAME, Class.new do
        def perform
          raise '失载作业的正文永远不应该被执行'
        end
      end)
    end

    def self.remove
      return unless FailurePathProbe.const_defined?(NAME, false)
      FailurePathProbe.send(:remove_const, NAME)
    end
  end
end

# 探针主体：跑三轮，每轮都
#   1) 用正常 enqueue 放入两条作业（round 3 只为验证批次顺序）；
#   2) 用正常 work_off 分批租用执行，同时记录 :perform/:error/:failure 入场；
#   3) 在关键时点采样记录、候选集与日志；
#   4) 最后自校验，防止探针随上游实现漂移而给出错误结论。
class FailurePathProbe::Runner
  include ActiveSupport::Testing::TimeHelpers

  T0 = FailurePathProbe::T0
  PASS1_AT = FailurePathProbe::PASS1_AT
  PASS2_AT = FailurePathProbe::PASS2_AT
  BODY_CLASS_NAME = 'FailurePathProbe::AlwaysRaisingBody'.freeze
  ORPHAN_CLASS_NAME = 'FailurePathProbe::RetiredDeployJob'.freeze

  def initialize
    @clock_set = false
    @log_io = StringIO.new
    @events = []
    @reservations = []
    @rounds = []
    @pass = nil
  end

  def run
    prepare
    [true, false].each { |policy| run_round(policy) }
    run_order_control
    print_report
    verify
  ensure
    restore
  end

private

  # --- 基础设施 -------------------------------------------------------------

  def prepare
    # 探针自带后端，避免依赖调用方（CLI 或 rspec）的既有设置。
    @previous_logger = Delayed::Worker.logger
    Delayed::Worker.backend = :test
    Delayed::Worker.reset

    # 每个 Worker.new 都会重建 lifecycle，因此必须先建 worker、再挂回调。
    # 前两轮各用两个 worker，第三轮对照组只需要一个。
    @workers = {}
    (1..3).each do |round|
      @workers[[round, 1]] = build_worker("probe-round#{round}-pass1")
      @workers[[round, 2]] = build_worker("probe-round#{round}-pass2")
    end

    logger = Logger.new(@log_io)
    logger.formatter = proc { |_severity, _time, _prog, message| "#{message}\n" }
    Delayed::Worker.logger = logger

    register_callbacks
  end

  def register_callbacks
    lifecycle = Delayed::Worker.lifecycle
    [:perform, :error, :failure].each do |event|
      lifecycle.before(event) { |worker, job| record_event(event, worker, job) }
      lifecycle.around(event) { |worker, job, &block| observe_return(event, job, &block) }
    end
  end

  def build_worker(name)
    worker = Delayed::Worker.new(:quiet => true)
    worker.name = name
    worker
  end

  def record_event(event, worker, job)
    @events << {
      :round => @round,
      :pass => @pass,
      :event => event,
      :label => label_for(job),
      :attempts => job.attempts,
      :at => Time.current - T0,
      :worker => worker && worker.name
    }
  end

  # 记录 :perform 包装块的返回值 —— work_off 的成功/失败计数只认 run 的真假：
  #   true  -> success；false -> failure；nil -> 当作"没有活可做"，直接 break。
  # 正文失败路径在 run 里显式 return false；反序列化失败路径走到
  # `rescue DeserializationError` 分支，返回的是 failed(job) 的值：
  # failed 里 begin/rescue/ensure 的值取 begin 体，即 job.hook(:failure)，
  # 而失载时 payload_object 解析失败又被 hook 自己的 rescue 吞成 nil，
  # ensure 里 destroy / fail! 的返回值被丢弃。于是 run 返回 nil，
  # 终态作业被记成"没有作业"，work_off 的失败计数会少报、并提前结束本批。
  def observe_return(event, job, &block)
    entry = {:round => @round, :pass => @pass, :event => event,
             :label => label_for(job), :returned => nil}
    @reservations << entry
    value = block.call
    entry[:returned] = value.nil? ? 'nil（work_off 记为“没有作业”）' : value.inspect
    value
  end

  def at(time)
    travel_to(time, :with_usec => true)
    @clock_set = true
  end

  def restore
    Delayed::Worker.destroy_failed_jobs = true
    Delayed::Job.delete_all
    FailurePathProbe::RetiredClass.remove
    travel_back if @clock_set
    Delayed::Worker.logger = @previous_logger
  end

  # --- 单轮策略 -------------------------------------------------------------

  def run_round(policy)
    @round = @rounds.size + 1
    state = {:round => @round, :policy => policy, :snapshots => [],
             :availability => [], :passes => []}
    @rounds << state

    reset_store
    Delayed::Worker.destroy_failed_jobs = policy

    enqueue_pair(state)
    at(PASS1_AT)
    run_pass(state, 1, 2)
    snapshot_pass(state, 'after-pass1')
    probe_availability(state, PASS1_AT + 1)
    probe_availability(state, PASS2_AT - 1)
    probe_availability(state, PASS2_AT)

    run_pass(state, 2, 2)
    snapshot_pass(state, 'after-pass2')
    probe_availability(state, PASS2_AT)

    collect_final_state(state)
  end

  # 对照实验：把失载作业的优先级调高，让它在候选集里排到普通作业前面。
  # 由于失载作业的 :perform 包装块返回 nil，work_off 会把本批直接结束，
  # 同一批里排在后面的普通作业根本轮不到——这不是"租不到"，而是"本批被截断"。
  def run_order_control
    @round = @rounds.size + 1
    state = {:round => @round, :policy => false, :snapshots => [],
             :availability => [], :passes => [], :control => true}
    @rounds << state

    reset_store
    Delayed::Worker.destroy_failed_jobs = false
    at(T0)
    state[:body] = Delayed::Job.enqueue(FailurePathProbe::AlwaysRaisingBody.new,
                                        :run_at => T0, :priority => 10)
    state[:orphan] = enqueue_orphaned_record(T0, 0)
    state[:body].reload
    state[:orphan].reload

    at(PASS1_AT)
    run_pass(state, 1, 2)
    snapshot_pass(state, 'after-pass1')
    probe_availability(state, PASS1_AT + 1)
    collect_final_state(state)
  end

  def reset_store
    Delayed::Job.delete_all
    @log_io.truncate(0)
    @log_io.rewind
    FailurePathProbe::AlwaysRaisingBody.runs = 0
  end

  def enqueue_pair(state)
    at(T0)
    state[:body] = Delayed::Job.enqueue(FailurePathProbe::AlwaysRaisingBody.new, :run_at => T0)
    state[:orphan] = enqueue_orphaned_record(T0 + 1)

    # 真实后端里 worker 拿到的是重新读出的记录；内存后端会复用同一个对象，
    # 且 @payload_object 已在 enqueue 时缓存。必须 reload 才能让
    # "handler 指向本地不存在的类" 在租用后真的发生。
    state[:body].reload
    state[:orphan].reload

    snapshot(state, 'enqueued', state[:body])
    snapshot(state, 'enqueued', state[:orphan])
  end

  # 用正常 enqueue 入口写入一条持久化记录，然后让它的类从进程里消失，
  # 模拟"部署后 handler 仍指向一个本进程无法加载的类"。
  def enqueue_orphaned_record(run_at, priority = nil)
    FailurePathProbe::RetiredClass.install
    klass = FailurePathProbe.const_get(:RetiredDeployJob)
    options = {:run_at => run_at}
    options[:priority] = priority if priority
    job = Delayed::Job.enqueue(klass.new, options)
    FailurePathProbe::RetiredClass.remove
    job
  end

  def run_pass(state, index, number)
    worker = @workers[[state[:round], index]]
    @pass = index
    started = Time.current
    result = worker.work_off(number)
    state[:passes] << {:pass => index, :worker => worker.name,
                       :at => started - T0, :result => result,
                       :labels => reservations_for(state[:round], index).map { |r| r[:label] }.uniq}
  end

  def snapshot_pass(state, label)
    @pass = nil
    snapshot(state, label, state[:body])
    snapshot(state, label, state[:orphan])
  end

  def probe_availability(state, time)
    at(time)
    jobs = Delayed::Job.find_available('probe-observer', Delayed::Worker.read_ahead,
                                       Delayed::Worker.max_run_time)
    state[:availability] << {:at => time - T0, :labels => jobs.map { |job| label_for(job) }}
  end

  def collect_final_state(state)
    state[:final_store] = Delayed::Job.all.map { |job| row(job) }
    state[:log_lines] = @log_io.string.lines.map(&:chomp).select { |line| line.include?('FAILED') }
  end

  # --- 采样 -----------------------------------------------------------------

  def label_for(job)
    handler = job.handler.to_s
    return :body if handler.include?(BODY_CLASS_NAME)
    return :orphan if handler.include?(ORPHAN_CLASS_NAME)
    "unknown:#{handler}"
  end

  def label_text(label)
    case label
    when :body then '普通作业(body)'
    when :orphan then '失载作业(orphan)'
    else label.to_s
    end
  end

  def snapshot(state, label, job)
    state[:snapshots] << row(job).merge(:label => label)
  end

  def row(job)
    {:job => label_for(job),
     :handler => job.handler.to_s.strip,
     :attempts => job.attempts,
     :run_at => job.run_at,
     :failed_at => job.failed_at,
     :locked_by => job.locked_by,
     :locked_at => job.locked_at,
     :failed => job.failed?,
     :in_store => Delayed::Job.all.include?(job),
     :error => job.last_error && job.last_error.lines.first.to_s.strip}
  end

  # --- 输出 -----------------------------------------------------------------

  def print_report
    puts '=== delayed_job 失败路径诊断探针 ==='
    puts "T0 = #{T0.utc.iso8601}；以下 t 均为相对 T0 的秒数"
    puts "Worker.max_attempts(全局) = #{Delayed::Worker.max_attempts}；" \
         "普通作业自带 max_attempts = #{FailurePathProbe::AlwaysRaisingBody.new.max_attempts}"
    puts "租用权限（观察者与两个 worker 相同）：queues=#{Delayed::Worker.queues.inspect} " \
         "min_priority=#{Delayed::Worker.min_priority.inspect} " \
         "max_priority=#{Delayed::Worker.max_priority.inspect}"
    puts '注：内存测试后端的 id 是类级计数器，所有行共享同一 id，因此本探针用 handler 归属记录。'
    puts

    @rounds.each { |state| print_round(state) }
    print_explanation
  end

  def print_round(state)
    puts "--- round #{state[:round]}：#{round_title(state)} ---"
    puts '  enqueue 记录的 handler：'
    puts "    #{label_text(:body)}   #{state[:body].handler.to_s.strip.inspect}"
    puts "    #{label_text(:orphan)} #{state[:orphan].handler.to_s.strip.inspect}"
    puts
    print_events(state)
    print_passes(state)
    print_snapshots(state)
    print_availability(state)
    print_final_store(state)
    print_log_evidence(state)
    puts
  end

  def round_title(state)
    return '对照组：destroy_failed_jobs = false，失载作业优先级更高，排在候选集前面' if state[:control]
    "Delayed::Worker.destroy_failed_jobs = #{state[:policy]}"
  end

  def print_events(state)
    puts '  生命周期事件入场顺序（按发生先后）：'
    events = @events.select { |event| event[:round] == state[:round] }
    if events.empty?
      puts '    （无）'
    else
      events.each_with_index do |event, index|
        puts format('    %2d. :%-8s %-18s t=%+7.3fs attempts=%d worker=%s',
                    index + 1, event[:event], label_text(event[:label]),
                    event[:at], event[:attempts], event[:worker])
      end
    end
    puts
  end

  def print_passes(state)
    puts '  租用 + 执行（work_off 正常入口）：'
    state[:passes].each do |pass|
      puts format('    pass%d t=%+7.3fs worker=%-20s work_off -> %s（成功, 失败）',
                  pass[:pass], pass[:at], pass[:worker], pass[:result].inspect)
      reservations_for(state[:round], pass[:pass]).each do |item|
        puts format('      :%-8s %-18s 返回 %s', item[:event], label_text(item[:label]), item[:returned])
      end
      puts format('      实际被租用的作业：%s',
                  pass[:labels].map { |label| label_text(label) }.inspect)
    end
    puts
  end

  def print_snapshots(state)
    puts '  作业记录快照：'
    state[:snapshots].each do |snap|
      puts format('    %-12s %-18s attempts=%d run_at=%s failed_at=%s failed=%s in_store=%s',
                  snap[:label], label_text(snap[:job]), snap[:attempts],
                  rel(snap[:run_at]), rel(snap[:failed_at]), snap[:failed], snap[:in_store])
      puts format('                 locked_by=%-22s error=%s', snap[:locked_by].inspect,
                  snap[:error].inspect)
    end
    puts
  end

  def print_availability(state)
    puts '  可再租用扫描（find_available，与 worker 权限相同）：'
    state[:availability].each do |probe|
      labels = probe[:labels].map { |label| label_text(label) }
      puts format('    t=%+7.3fs -> %s', probe[:at],
                  labels.empty? ? '[]（租不到任何作业）' : labels.inspect)
    end
    puts
  end

  def print_final_store(state)
    puts '  最终存储状态：'
    if state[:final_store].empty?
      puts '    （空——队列里没有留下任何作业记录）'
    else
      state[:final_store].each do |stored|
        puts format('    %-18s attempts=%d run_at=%s failed_at=%s failed=%s locked_by=%s',
                    label_text(stored[:job]), stored[:attempts], rel(stored[:run_at]),
                    rel(stored[:failed_at]), stored[:failed], stored[:locked_by].inspect)
        puts format('      last_error=%s', stored[:error].inspect)
        puts format('      handler=%s', stored[:handler].inspect)
      end
    end
    puts
  end

  def print_log_evidence(state)
    puts '  工作者日志中的终态证据（FAILED 行）：'
    if state[:log_lines].empty?
      puts '    （无）'
    else
      state[:log_lines].each { |line| puts "    #{line}" }
    end
    puts
  end

  def print_explanation
    puts '=== 结论 ==='
    puts '1) 为什么两条作业结束时都能触发 :failure'
    puts '   failed(job) 是唯一终态漏斗，两种路径最终都汇到它，所以 :failure 一定入场：'
    puts '   - 普通作业：正文抛错 -> run 的 rescue Exception -> lifecycle(:error) -> handle_failed_job'
    puts '     -> reschedule；attempts 自增后若仍 < max_attempts，只改 run_at 并 unlock（无终态）；'
    puts '     自增后达到 max_attempts 时才走 reschedule 的 else 分支 -> failed -> lifecycle(:failure)。'
    puts '   - 失载作业：run 调 invoke_job 时 payload_object 反序列化就抛 DeserializationError，'
    puts '     被 run 中排在 rescue Exception 之前的 rescue DeserializationError 直接接住 -> failed，'
    puts '     完全不经过 reschedule。因此 attempts 恒为 0、lifecycle(:error) 从不入场'
    puts '     （invoke_job 里的 hook(:error) 也会被 hook 自身的 rescue DeserializationError 吞掉）。'
    puts '   值班只看到一条 failure 却无法区分，根因就在这里：两种情形 :failure 都只有一次，'
    puts '   必须把 :error 是否入场、attempts 是否随重试增长、run_at 是否被推迟放在一起看。'
    puts
    puts '2) 为什么权限相同的后续 worker 只能租到"进入退避的普通作业"'
    puts '   - 普通作业第一次失败后 failed_at 仍为 nil，run_at 被推到 now + 1**4 + 5 = +6s，锁已释放；'
    puts '     find_available 的 run_at <= db_time_now 谓词让它暂时不可租，越过 run_at 又重新出现。'
    puts '   - 失载作业当次即终态：destroy_failed_jobs=true 时行被删除；=false 时 fail! 写入 failed_at，'
    puts '     find_available 永远用 !j.failed? 过滤它。所以后续 worker 的候选集里只剩普通作业。'
    puts
    puts '3) 两种终态策略留下的证据'
    puts '   - destroy_failed_jobs = true：队列 0 行。唯一痕迹是 worker 日志里的'
    puts '     "FAILED permanently ..." 行（以及外部监控/探针自己的记录）；'
    puts '     handler、last_error、attempts 随行销毁，事后无法复查。'
    puts '   - destroy_failed_jobs = false：两条行都留着，failed_at / last_error / handler / attempts'
    puts '     完整可查；但两行都 failed，同样不会再被任何 worker 租用。'
    puts '     区分点仍然是：普通作业 attempts=2 且 :error 入场两次；失载作业 attempts=0、无 :error、'
    puts '     last_error 以 "Job failed to load:" 开头。'
    puts
    puts '4) 顺带暴露的一处计数陷阱'
    puts '   失载作业的 :perform 包装块返回 nil（run 走 rescue DeserializationError ->'
    puts '   failed -> job.hook(:failure)，失载时 hook 又把 DeserializationError 吞成 nil），'
    puts '   work_off 把 nil 当成"没有活可做"而 break；普通作业则显式 return false 被计为失败。'
    puts '   所以日志里两条都写了 FAILED，但 work_off 的失败计数只加一；而且如果失载作业'
    puts '   排在候选集前面，本批会提前结束，后面的普通作业要等下一批才会被租到。'
    puts
  end

  def rel(time)
    return '-' if time.nil?
    format('%+.3fs', time - T0)
  end

  # --- 自校验 ---------------------------------------------------------------

  def verify
    problems = []
    @rounds.each { |state| check_round(state, problems) }

    if problems.empty?
      puts "校验通过：#{@rounds.size} 轮（两种终态策略 + 一个顺序对照组）的" \
           '事件顺序 / attempts / 可租时点 / 终态均符合预期'
      0
    else
      puts '校验失败：'
      problems.each { |problem| puts "  - #{problem}" }
      1
    end
  end

  def check_round(state, problems)
    tag = if state[:control]
            "round#{state[:round]}(对照组)"
          else
            "round#{state[:round]}(destroy_failed_jobs=#{state[:policy]})"
          end
    if state[:control]
      check_control(state, tag, problems)
    else
      check_event_sequences(state, tag, problems)
      check_snapshots(state, tag, problems)
      check_passes(state, tag, problems)
      check_availability(state, tag, problems)
      check_final_store(state, tag, problems)
    end
  end

  # 对照组：失载作业排在候选集最前面、优先级最高。
  # 它被租到、跑完、返回 nil 之后，work_off 直接结束本批，
  # 连 2 个作业的预算都没用完，排在后面的普通作业一次都没被碰。
  def check_control(state, tag, problems)
    pass = state[:passes][0]
    expect(problems, "#{tag} work_off 计数", pass[:result], [0, 0])
    expect(problems, "#{tag} 本批真正被租用的作业", pass[:labels], [:orphan])
    expect(problems, "#{tag} 失载作业返回值", reservation_returns(state, 1, :perform, :orphan),
           ['nil（work_off 记为“没有作业”）'])
    expect(problems, "#{tag} 普通作业一次都没执行", state[:body].attempts, 0)
    expect(problems, "#{tag} 普通作业仍可租", availability_at(state, PASS1_AT + 1), [:body])
    expect(problems, "#{tag} 失载作业已终态", state[:orphan].failed?, true)
  end

  def check_event_sequences(state, tag, problems)
    body_events = events_for(state[:round], :body)
    orphan_events = events_for(state[:round], :orphan)

    expect(problems, "#{tag} 普通作业事件序列", body_events.map { |e| e[:event] },
           [:perform, :error, :perform, :error, :failure])
    expect(problems, "#{tag} 普通作业 :perform 入场 attempts",
           body_events.select { |e| e[:event] == :perform }.map { |e| e[:attempts] }, [0, 1])
    expect(problems, "#{tag} 普通作业 :error 入场 attempts",
           body_events.select { |e| e[:event] == :error }.map { |e| e[:attempts] }, [0, 1])
    expect(problems, "#{tag} 普通作业 :failure 入场 attempts",
           body_events.select { |e| e[:event] == :failure }.map { |e| e[:attempts] }, [2])

    expect(problems, "#{tag} 失载作业事件序列", orphan_events.map { |e| e[:event] },
           [:perform, :failure])
    expect(problems, "#{tag} 失载作业 :perform 入场 attempts",
           orphan_events.select { |e| e[:event] == :perform }.map { |e| e[:attempts] }, [0])
    expect(problems, "#{tag} 失载作业 :failure 入场 attempts",
           orphan_events.select { |e| e[:event] == :failure }.map { |e| e[:attempts] }, [0])
    expect(problems, "#{tag} 失载作业是否有 :error 入场",
           orphan_events.any? { |e| e[:event] == :error }, false)
  end

  def check_snapshots(state, tag, problems)
    pass1_body = snapshot_for(state, 'after-pass1', :body)
    expect(problems, "#{tag} pass1 后普通作业 attempts", pass1_body[:attempts], 1)
    expect(problems, "#{tag} pass1 后普通作业 run_at", pass1_body[:run_at], PASS2_AT)
    expect(problems, "#{tag} pass1 后普通作业 failed_at", pass1_body[:failed_at], nil)
    expect(problems, "#{tag} pass1 后普通作业仍在队列", pass1_body[:in_store], true)
    expect(problems, "#{tag} pass1 后普通作业已解锁", pass1_body[:locked_by], nil)

    pass1_orphan = snapshot_for(state, 'after-pass1', :orphan)
    expect(problems, "#{tag} pass1 后失载作业 attempts", pass1_orphan[:attempts], 0)
    expect(problems, "#{tag} pass1 后失载作业 run_at 未被推迟", pass1_orphan[:run_at], T0 + 1)

    pass2_body = snapshot_for(state, 'after-pass2', :body)
    expect(problems, "#{tag} pass2 后普通作业 attempts", pass2_body[:attempts], 2)
  end

  def check_passes(state, tag, problems)
    expect(problems, "#{tag} pass1 处理计数（正文失败计 false，失载返回 nil 被当无作业）",
           state[:passes][0][:result], [0, 1])
    expect(problems, "#{tag} pass1 实际被租用的作业", state[:passes][0][:labels], [:body, :orphan])
    expect(problems, "#{tag} pass2 处理计数", state[:passes][1][:result], [0, 1])
    expect(problems, "#{tag} pass2 实际被租用的作业", state[:passes][1][:labels], [:body])

    expect(problems, "#{tag} 普通作业 :perform 返回体",
           reservation_returns(state, 1, :perform, :body), ['false'])
    expect(problems, "#{tag} 失载作业 :perform 返回体",
           reservation_returns(state, 1, :perform, :orphan), ['nil（work_off 记为“没有作业”）'])
    expect(problems, "#{tag} 普通作业 pass2 :perform 返回体",
           reservation_returns(state, 2, :perform, :body), ['false'])
  end

  def check_availability(state, tag, problems)
    expect(problems, "#{tag} 退避中(t=+31)候选", availability_at(state, PASS1_AT + 1), [])
    expect(problems, "#{tag} 退避未到(t=+35)候选", availability_at(state, PASS2_AT - 1), [])
    expect(problems, "#{tag} 退避到期(t=+36)候选", availability_at(state, PASS2_AT), [:body])
    expect(problems, "#{tag} 终态后候选", availability_at(state, PASS2_AT, true), [])
  end

  def check_final_store(state, tag, problems)
    final = state[:final_store]
    if state[:policy]
      expect(problems, "#{tag} 终态存储行数", final.size, 0)
    else
      check_retained_evidence(tag, final, problems)
    end
  end

  def check_retained_evidence(tag, final, problems)
    expect(problems, "#{tag} 终态存储作业", final.map { |row| row[:job] }.sort, [:body, :orphan])
    body_row = final.detect { |row| row[:job] == :body }
    orphan_row = final.detect { |row| row[:job] == :orphan }
    expect(problems, "#{tag} 普通作业终态 attempts", body_row[:attempts], 2)
    expect(problems, "#{tag} 普通作业终态 failed", body_row[:failed], true)
    expect(problems, "#{tag} 失载作业终态 attempts", orphan_row[:attempts], 0)
    expect(problems, "#{tag} 失载作业终态 failed", orphan_row[:failed], true)
    expect(problems, "#{tag} 失载作业 last_error 类型",
           orphan_row[:error].to_s.start_with?('Job failed to load:'), true)
  end

  def reservations_for(round, pass)
    @reservations.select { |item| item[:round] == round && item[:pass] == pass }
  end

  def reservation_returns(state, pass, event, label)
    reservations_for(state[:round], pass)
      .select { |item| item[:event] == event && item[:label] == label }
      .map { |item| item[:returned] }
  end

  def events_for(round, label)
    @events.select { |event| event[:round] == round && event[:label] == label }
  end

  def snapshot_for(state, label, job)
    state[:snapshots].detect { |snap| snap[:label] == label && snap[:job] == job }
  end

  def availability_at(state, time, last = false)
    probes = state[:availability].select { |probe| probe[:at] == time - T0 }
    (last ? probes.last : probes.first)[:labels]
  end

  def expect(problems, label, actual, expected)
    return if actual == expected
    problems << "#{label}: 期望 #{expected.inspect}，实际 #{actual.inspect}"
  end
end

exit(FailurePathProbe::Runner.new.run) if $PROGRAM_NAME == __FILE__

