// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package chat

import (
	"container/list"
	"crypto/sha256"
	"fmt"
	"sync"
)

// Key identifies a cached response: the same prompt, max_tokens and user.
type Key [sha256.Size]byte

// NewKey returns the cache key for one request.
func NewKey(prompt string, maxTokens int, user string) Key {
	h := sha256.New()
	// Length prefixes keep ("ab", "c") and ("a", "bc") apart.
	fmt.Fprintf(h, "%d:%s|%d|%d:%s", len(prompt), prompt, maxTokens, len(user), user)
	var k Key
	h.Sum(k[:0])
	return k
}

// Cache is the response cache in front of the model server, and the fault knob
// for state C of the demo. It is a deliberate fault, not a pattern to copy.
//
// Every entry keeps one response padded to a fixed size (itemBytes), so memory
// use follows the item count: 64 items of 256 KiB come to about 16 MiB. Eviction
// is least recently used. With maxItems set to 0 the cache never evicts. The load
// generator sends a unique user with every request, so every request adds an
// entry and nothing is ever reused, and the pod grows until it reaches its memory
// limit and is OOMKilled.
type Cache struct {
	mu        sync.Mutex
	maxItems  int // 0 means unbounded
	itemBytes int
	order     *list.List // front is the most recently used entry
	items     map[Key]*list.Element
	bytes     int64
}

type entry struct {
	key Key
	buf []byte // the response, then padding up to itemBytes
	n   int    // length of the response at the start of buf
}

// NewCache returns a cache that holds up to maxItems responses (0 means no limit),
// each padded to itemKB kibibytes (0 means no padding).
func NewCache(maxItems, itemKB int) *Cache {
	return &Cache{
		maxItems:  maxItems,
		itemBytes: itemKB * 1024,
		order:     list.New(),
		items:     make(map[Key]*list.Element),
	}
}

// Get returns the response cached under k and marks it as recently used.
func (c *Cache) Get(k Key) (string, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	el, ok := c.items[k]
	if !ok {
		return "", false
	}
	c.order.MoveToFront(el)
	e := el.Value.(*entry)
	return string(e.buf[:e.n]), true
}

// Put stores text under k. A bounded cache that is full first drops its least
// recently used entries.
func (c *Cache) Put(k Key, text string) {
	buf := padded(text, c.itemBytes)

	c.mu.Lock()
	defer c.mu.Unlock()
	if el, ok := c.items[k]; ok {
		e := el.Value.(*entry)
		c.bytes += int64(len(buf) - len(e.buf))
		e.buf, e.n = buf, len(text)
		c.order.MoveToFront(el)
		return
	}
	c.items[k] = c.order.PushFront(&entry{key: k, buf: buf, n: len(text)})
	c.bytes += int64(len(buf))
	for c.maxItems > 0 && c.order.Len() > c.maxItems {
		oldest := c.order.Back()
		e := oldest.Value.(*entry)
		c.order.Remove(oldest)
		delete(c.items, e.key)
		c.bytes -= int64(len(e.buf))
	}
}

// Len returns the number of cached responses.
func (c *Cache) Len() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.order.Len()
}

// Bytes returns the size of all cached buffers, padding included.
func (c *Cache) Bytes() int64 {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.bytes
}

// padded copies text into a buffer of at least size bytes and fills the rest with
// spaces. The fill matters: memory pages that are allocated but never written may
// not count toward the container's memory use, and the point of the padding is
// that every entry costs its full size.
func padded(text string, size int) []byte {
	buf := make([]byte, max(size, len(text)))
	n := copy(buf, text)
	if n < len(buf) {
		buf[n] = ' '
		for filled := n + 1; filled < len(buf); {
			filled += copy(buf[filled:], buf[n:filled])
		}
	}
	return buf
}
