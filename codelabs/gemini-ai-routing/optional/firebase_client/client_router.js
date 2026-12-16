/*
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { initializeApp } from "firebase/app";
import { initializeAppCheck, ReCaptchaEnterpriseProvider } from "firebase/app-check";
import { getAI, getGenerativeModel, GoogleAIBackend, InferenceMode } from "firebase/ai";
import { fetchAndActivate, getRemoteConfig, getString } from "firebase/remote-config";

export async function createClientRouter(firebaseConfig, recaptchaSiteKey) {
  const app = initializeApp(firebaseConfig);

  if (recaptchaSiteKey) {
    initializeAppCheck(app, {
      provider: new ReCaptchaEnterpriseProvider(recaptchaSiteKey),
      isTokenAutoRefreshEnabled: true,
    });
  }

  const remoteConfig = getRemoteConfig(app);
  remoteConfig.defaultConfig = {
    support_cloud_model: "gemini-3.5-flash-lite",
  };
  await fetchAndActivate(remoteConfig);

  const cloudFallbackModel = getString(remoteConfig, "support_cloud_model");
  const ai = getAI(app, { backend: new GoogleAIBackend() });

  const hybridModel = getGenerativeModel(ai, {
    mode: InferenceMode.PREFER_ON_DEVICE,
    inCloudParams: { model: cloudFallbackModel },
  });

  return async function handleClientPrompt(promptText) {
    const result = await hybridModel.generateContent(promptText);
    return {
      text: result.response.text(),
      inferenceSource: result.response.inferenceSource,
      cloudFallbackModel,
    };
  };
}
