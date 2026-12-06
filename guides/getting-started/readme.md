# Getting Started

This guide explains how to use the `async-pool` gem to manage connection pooling.

## Installation

Add this gem to your project:

~~~ bash
$ bundle add async-pool
~~~

## Core Concepts

- {ruby Async::Pool::Controller} provides support for both singleplex (one stream at a time) and multiplex resources (multiple streams at a time).
- {ruby Async::Pool::Resource} is provided as an interface and to document how to use the pools. However, you wouldn't need to use this in practice and just implement the appropriate interface on your own objects.

## Simplex Usage

A simplex pool is one where each resource can only be used one at a time. This is the most common type of pool, where each resource represents a single connection, e.g. `HTTP/1`.

~~~ ruby
pool = Async::Pool::Controller.new(Async::Pool::Resource)

pool.acquire do |resource|
	# resource is implicitly released when exiting the block.
end

resource = pool.acquire

# Return the resource back to the pool:
pool.release(resource)
~~~

## Multiplex Usage

A multiplex pool is one where each resource can be used multiple times concurrently. This is useful for resources that can handle multiple connections at once, e.g. `HTTP/2`.

~~~ ruby
pool = Async::Pool::Controller.wrap do
	# This resource can be used concurrently by up to 4 tasks:
	Async::Pool::Resource.new(2)
end

resources = 4.times.map do
	# Acquire a resource from the pool:
	pool.acquire
end

resources.each do |resource|
	# Return the resource back to the pool:
	pool.release(resource)
end
~~~

## Capability-Based Acquisition

A single pool can hold connections with different capabilities. Some connections can carry multiple parallel streams (multiplex, e.g. `HTTP/2`), while others only support ordinary one-at-a-time read/write work (singleplex, e.g. `HTTP/1.1`). Declare the capability you need when acquiring and the pool will only hand you a matching connection:

~~~ ruby
pool = Async::Pool::Controller.new do |requirement|
	if requirement.multiplex?
		# A connection capable of parallel streams:
		Async::Pool::Resource.new(2)
	else
		# An ordinary read/write connection:
		Async::Pool::Resource.new(1)
	end
end

# Waits until a multiplex connection is available:
pool.acquire(multiplex: true) do |connection|
	# ...
end

# Accepts any connection for ordinary read/write work:
pool.acquire(multiplex: false) do |connection|
	# ...
end
~~~

The two capability classes do not block each other: a request that can be served by an idle connection is granted immediately even while another request is still waiting for a capability it cannot use. The requirement is captured once when you call {ruby Async::Pool::Controller#acquire} and stays fixed for the whole lease, so a connection's labels changing while it is in use never changes what the holder is entitled to.

A resource advertises its capability with {ruby Async::Pool::Resource#multiplex?} (derived from its concurrency by default) and matches a request through {ruby Async::Pool::Resource#supports?}. The constructor may ignore the requirement argument; the legacy `pool.acquire` call without a keyword continues to accept any resource.

An invalid `multiplex:` value raises an `ArgumentError` from the caller's configuration without ever invoking the constructor, whereas a constructor that raises still propagates as the underlying connection failure.

## Limit and Concurrency

There are two key parameters to consider when using a pool:

- `limit` is the maximum number of resources that can be acquired at once.
- `concurrency` is the maximum number of resources that can be created concurrently.

If the pool does not have any resources available, and the number of resources is less than the limit, a new resource will be created, otherwise the task will wait until a resource is available.

Creating resources can take time, and if multiple tasks are waiting for resources, it may be beneficial to create resources concurrently. Simplex resources are probably better created concurrently, while multiplex resources may be better created serially, as after a resource is created, it can be used by multiple tasks.
