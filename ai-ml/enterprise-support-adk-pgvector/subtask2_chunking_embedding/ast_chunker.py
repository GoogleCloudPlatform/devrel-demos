# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import mistune


class HeadingAwareChunker:
    def __init__(self):
        self.markdown_parser = mistune.create_markdown(renderer=None)

    def _extract_text(self, token: dict) -> str:
        text = token.get("raw", "")
        for child in token.get("children", []):
            text += self._extract_text(child)
        return text

    def chunk_document(self, doc_title: str, markdown_text: str) -> list[dict]:
        tokens = self.markdown_parser.parse(markdown_text)[0]
        chunks = []
        current_ancestors = [doc_title]
        current_buffer = []

        for token in tokens:
            t_type = token.get("type")

            if t_type == "heading":
                if current_buffer:
                    chunks.append({
                        "hierarchy": " > ".join(current_ancestors),
                        "content": "\n".join(current_buffer).strip()
                    })
                    current_buffer = []

                level = token["attrs"]["level"]
                heading_text = self._extract_text(token)

                if level - 1 <= len(current_ancestors):
                    current_ancestors = current_ancestors[:level - 1]

                current_ancestors.append(heading_text)
            else:
                raw_text = self._extract_text(token)
                if raw_text.strip():
                    current_buffer.append(raw_text.strip())

        if current_buffer:
            chunks.append({
                "hierarchy": " > ".join(current_ancestors),
                "content": "\n".join(current_buffer).strip()
            })

        return chunks
