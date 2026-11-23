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

package loadgen

// Prompts are the short prompts the load generator cycles through. Short prompts
// and a small max_tokens keep each request cheap, so the request rate depends on
// how many requests the model server runs at once.
var Prompts = []string{
	"Give me one tip for writing clear commit messages.",
	"Explain what a Kubernetes Service does in two sentences.",
	"Suggest a name for a small coffee shop.",
	"What is the boiling point of water at sea level?",
	"Write a haiku about autumn rain.",
	"List three uses for a paperclip.",
	"Summarize the plot of Romeo and Juliet in one sentence.",
	"How do I reverse a list in Python?",
	"What does HTTP status code 404 mean?",
	"Translate 'good morning' into Spanish.",
	"Define latency in one line.",
	"Suggest a weekend hobby that costs little.",
	"What is the capital of Australia?",
	"Explain recursion to a ten-year-old in two sentences.",
	"Write a short thank-you note to a colleague.",
	"Name the three primary colors.",
	"What does a load balancer do?",
	"Give me a fun fact about octopuses.",
	"How many minutes are in a day?",
	"Recommend one habit for better sleep.",
}
