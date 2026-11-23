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
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
)

const maxUpstreamBytes = 4 << 20

// upstream calls the OpenAI-compatible chat completions API that vLLM serves.
type upstream struct {
	url    string
	model  string
	client *http.Client
}

func newUpstream(baseURL, model string) *upstream {
	t := http.DefaultTransport.(*http.Transport).Clone()
	// The default keeps 2 idle connections per host; the load generator runs more
	// requests than that at once.
	t.MaxIdleConnsPerHost = 64
	// No client timeout: every call carries a context with the configured deadline.
	return &upstream{url: baseURL + "/v1/chat/completions", model: model, client: &http.Client{Transport: t}}
}

type message struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

type completionRequest struct {
	Model     string    `json:"model"`
	Messages  []message `json:"messages"`
	MaxTokens int       `json:"max_tokens"`
	User      string    `json:"user,omitempty"`
}

type completionResponse struct {
	Choices []struct {
		Message message `json:"message"`
	} `json:"choices"`
}

// statusError is a non-2xx answer from the model server.
type statusError struct {
	code int
	body string
}

func (e *statusError) Error() string {
	if e.body == "" {
		return fmt.Sprintf("model server returned HTTP %d", e.code)
	}
	return fmt.Sprintf("model server returned HTTP %d: %s", e.code, e.body)
}

// complete sends one prompt and returns the text of the first choice.
func (u *upstream) complete(ctx context.Context, req Request) (string, error) {
	body, err := json.Marshal(completionRequest{
		Model:     u.model,
		Messages:  []message{{Role: "user", Content: req.Prompt}},
		MaxTokens: req.MaxTokens,
		User:      req.User,
	})
	if err != nil {
		return "", err
	}
	hreq, err := http.NewRequestWithContext(ctx, http.MethodPost, u.url, bytes.NewReader(body))
	if err != nil {
		return "", err
	}
	hreq.Header.Set("Content-Type", "application/json")

	resp, err := u.client.Do(hreq)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()

	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		snippet, _ := io.ReadAll(io.LimitReader(resp.Body, 300))
		return "", &statusError{code: resp.StatusCode, body: strings.TrimSpace(string(snippet))}
	}
	var out completionResponse
	if err := json.NewDecoder(io.LimitReader(resp.Body, maxUpstreamBytes)).Decode(&out); err != nil {
		return "", fmt.Errorf("decode model server response: %w", err)
	}
	if len(out.Choices) == 0 {
		return "", errors.New("model server response has no choices")
	}
	return out.Choices[0].Message.Content, nil
}
