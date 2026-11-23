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
	"fmt"
	"strings"
	"testing"
)

func key(i int) Key { return NewKey("prompt", 16, fmt.Sprintf("user-%d", i)) }

func TestNewKeySeparatesFields(t *testing.T) {
	if NewKey("ab", 1, "c") == NewKey("a", 1, "bc") {
		t.Error("keys for (ab, c) and (a, bc) collide")
	}
	if NewKey("p", 16, "u") == NewKey("p", 32, "u") {
		t.Error("max_tokens is not part of the key")
	}
	if NewKey("p", 16, "u") != NewKey("p", 16, "u") {
		t.Error("the same request gives different keys")
	}
}

func TestCacheBoundedEvictsLeastRecentlyUsed(t *testing.T) {
	c := NewCache(3, 1)
	for i := range 3 {
		c.Put(key(i), fmt.Sprintf("answer %d", i))
	}
	if _, ok := c.Get(key(0)); !ok { // key 0 is now the most recently used
		t.Fatal("key 0 missing before any eviction")
	}
	c.Put(key(3), "answer 3") // evicts key 1, the least recently used

	if _, ok := c.Get(key(1)); ok {
		t.Error("key 1 should have been evicted")
	}
	for _, i := range []int{0, 2, 3} {
		if got, ok := c.Get(key(i)); !ok || got != fmt.Sprintf("answer %d", i) {
			t.Errorf("Get(key %d) = %q, %v; want the cached answer", i, got, ok)
		}
	}

	for i := 4; i < 50; i++ {
		c.Put(key(i), "more")
	}
	if c.Len() != 3 {
		t.Errorf("Len() = %d, want it to stay at 3", c.Len())
	}
	if c.Bytes() != 3*1024 {
		t.Errorf("Bytes() = %d, want %d", c.Bytes(), 3*1024)
	}
}

func TestCacheUnboundedKeepsGrowing(t *testing.T) {
	c := NewCache(0, 2)
	for i := range 500 {
		c.Put(key(i), "answer")
		if c.Len() != i+1 {
			t.Fatalf("after %d puts Len() = %d", i+1, c.Len())
		}
	}
	if want := int64(500 * 2 * 1024); c.Bytes() != want {
		t.Errorf("Bytes() = %d, want %d", c.Bytes(), want)
	}
	if _, ok := c.Get(key(0)); !ok {
		t.Error("an unbounded cache dropped its first entry")
	}
}

func TestCachePutSameKeyReplaces(t *testing.T) {
	c := NewCache(2, 1)
	c.Put(key(1), "old")
	c.Put(key(1), "new")
	if got, _ := c.Get(key(1)); got != "new" {
		t.Errorf("Get = %q, want new", got)
	}
	if c.Len() != 1 || c.Bytes() != 1024 {
		t.Errorf("Len, Bytes = %d, %d; want 1, 1024", c.Len(), c.Bytes())
	}
}

func TestPaddedWritesEveryByte(t *testing.T) {
	buf := padded("hello", 300_000)
	if len(buf) != 300_000 {
		t.Fatalf("len = %d, want 300000", len(buf))
	}
	if string(buf[:5]) != "hello" {
		t.Errorf("prefix = %q, want hello", buf[:5])
	}
	if spaces := strings.Count(string(buf[5:]), " "); spaces != len(buf)-5 {
		t.Errorf("padding has %d spaces, want %d", spaces, len(buf)-5)
	}

	long := strings.Repeat("x", 2048)
	if got := padded(long, 1024); string(got) != long {
		t.Error("a response longer than the item size must be kept whole")
	}
	if got := padded("", 0); len(got) != 0 {
		t.Errorf("padded(\"\", 0) has %d bytes, want 0", len(got))
	}
}
