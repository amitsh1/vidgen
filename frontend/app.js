const MAX_IMAGE_BYTES = 6 * 1024 * 1024; // 6 MB (safe for API Gateway 10 MB limit after base64)
const POLL_INTERVAL_MS = 10000;
const AUTH_STORAGE_KEY = "vidgen_cognito_tokens";
const PKCE_VERIFIER_KEY = "vidgen_pkce_verifier";
const OAUTH_STATE_KEY = "vidgen_oauth_state";

let apiBaseUrl = "";
let authConfig = null; // { cognitoDomain, cognitoClientId, redirectUri }
let selectedImage = null; // { filename, base64 }
let activeJobId = null;
let pollTimer = null;

const els = {
  apiStatus: document.getElementById("apiStatus"),
  apiStatusText: document.getElementById("apiStatusText"),
  userChip: document.getElementById("userChip"),
  userEmail: document.getElementById("userEmail"),
  signOutBtn: document.getElementById("signOutBtn"),
  authGate: document.getElementById("authGate"),
  authError: document.getElementById("authError"),
  googleSignInBtn: document.getElementById("googleSignInBtn"),
  workspace: document.getElementById("workspace"),
  userPrompt: document.getElementById("userPrompt"),
  finalPrompt: document.getElementById("finalPrompt"),
  instanceType: document.getElementById("instanceType"),
  enhanceBtn: document.getElementById("enhanceBtn"),
  generateBtn: document.getElementById("generateBtn"),
  dropZone: document.getElementById("dropZone"),
  imageInput: document.getElementById("imageInput"),
  dropPlaceholder: document.getElementById("dropPlaceholder"),
  imagePreviewWrap: document.getElementById("imagePreviewWrap"),
  imagePreview: document.getElementById("imagePreview"),
  imageName: document.getElementById("imageName"),
  clearImageBtn: document.getElementById("clearImageBtn"),
  errorBanner: document.getElementById("errorBanner"),
  emptyStage: document.getElementById("emptyStage"),
  progressSection: document.getElementById("progressSection"),
  activeJobName: document.getElementById("activeJobName"),
  jobMode: document.getElementById("jobMode"),
  jobInstance: document.getElementById("jobInstance"),
  jobCreated: document.getElementById("jobCreated"),
  jobDuration: document.getElementById("jobDuration"),
  jobPromptWrap: document.getElementById("jobPromptWrap"),
  jobPromptText: document.getElementById("jobPromptText"),
  togglePromptBtn: document.getElementById("togglePromptBtn"),
  copyPromptBtn: document.getElementById("copyPromptBtn"),
  jobInputImageWrap: document.getElementById("jobInputImageWrap"),
  jobInputImage: document.getElementById("jobInputImage"),
  progressBarFill: document.getElementById("progressBarFill"),
  progressMessage: document.getElementById("progressMessage"),
  progressPct: document.getElementById("progressPct"),
  jobStatusBadge: document.getElementById("jobStatusBadge"),
  videoSection: document.getElementById("videoSection"),
  videoPlayer: document.getElementById("videoPlayer"),
  downloadLink: document.getElementById("downloadLink"),
  completedJobName: document.getElementById("completedJobName"),
  jobsList: document.getElementById("jobsList"),
  refreshJobsBtn: document.getElementById("refreshJobsBtn"),
};

function showError(message) {
  els.errorBanner.textContent = message;
  els.errorBanner.classList.remove("hidden");
}

function clearError() {
  els.errorBanner.textContent = "";
  els.errorBanner.classList.add("hidden");
}

function setStatusBadge(status) {
  els.jobStatusBadge.textContent = status;
  els.jobStatusBadge.className = `status-badge status-${status}`;
  els.jobStatusBadge.classList.remove("hidden");
}

function base64UrlEncode(bytes) {
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function generateRandomString(byteLength = 32) {
  const bytes = new Uint8Array(byteLength);
  crypto.getRandomValues(bytes);
  return base64UrlEncode(bytes);
}

async function computePkceChallenge(verifier) {
  const data = new TextEncoder().encode(verifier);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return base64UrlEncode(new Uint8Array(digest));
}

function decodeJwtPayload(token) {
  try {
    const part = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = part + "=".repeat((4 - (part.length % 4)) % 4);
    const json = decodeURIComponent(
      atob(padded)
        .split("")
        .map((c) => "%" + ("00" + c.charCodeAt(0).toString(16)).slice(-2))
        .join("")
    );
    return JSON.parse(json);
  } catch {
    return null;
  }
}

function getStoredTokens() {
  try {
    const raw = sessionStorage.getItem(AUTH_STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function saveTokens(tokenResp, existingRefreshToken = null) {
  const expiresIn = Number(tokenResp.expires_in || 3600);
  const tokens = {
    id_token: tokenResp.id_token,
    access_token: tokenResp.access_token,
    refresh_token: tokenResp.refresh_token || existingRefreshToken || null,
    expires_at: Date.now() + expiresIn * 1000,
  };
  sessionStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(tokens));
  return tokens;
}

function clearTokens() {
  sessionStorage.removeItem(AUTH_STORAGE_KEY);
  sessionStorage.removeItem(PKCE_VERIFIER_KEY);
  sessionStorage.removeItem(OAUTH_STATE_KEY);
}

function showAuthGate(errorMsg = "") {
  stopPolling();
  els.workspace.classList.add("hidden");
  els.userChip.classList.add("hidden");
  els.authGate.classList.remove("hidden");
  if (errorMsg) {
    els.authError.textContent = errorMsg;
    els.authError.classList.remove("hidden");
  } else {
    els.authError.textContent = "";
    els.authError.classList.add("hidden");
  }
}

function showAuthenticatedUi(idToken) {
  const claims = decodeJwtPayload(idToken) || {};
  els.userEmail.textContent = claims.email || claims.name || "Signed in";
  els.userChip.classList.remove("hidden");
  els.authGate.classList.add("hidden");
  els.workspace.classList.remove("hidden");
}

async function startGoogleSignIn() {
  if (!authConfig) {
    showAuthGate("Cognito configuration not loaded.");
    return;
  }
  const verifier = generateRandomString(32);
  const state = generateRandomString(16);
  const challenge = await computePkceChallenge(verifier);
  sessionStorage.setItem(PKCE_VERIFIER_KEY, verifier);
  sessionStorage.setItem(OAUTH_STATE_KEY, state);

  const params = new URLSearchParams({
    identity_provider: "Google",
    response_type: "code",
    client_id: authConfig.cognitoClientId,
    redirect_uri: authConfig.redirectUri,
    scope: "openid email profile",
    code_challenge: challenge,
    code_challenge_method: "S256",
    state,
  });
  window.location.assign(`${authConfig.cognitoDomain}/oauth2/authorize?${params.toString()}`);
}

function signOut() {
  clearTokens();
  if (authConfig) {
    const params = new URLSearchParams({
      client_id: authConfig.cognitoClientId,
      logout_uri: authConfig.redirectUri,
    });
    window.location.assign(`${authConfig.cognitoDomain}/logout?${params.toString()}`);
  } else {
    showAuthGate();
  }
}

async function exchangeAuthCode(code) {
  const verifier = sessionStorage.getItem(PKCE_VERIFIER_KEY);
  if (!verifier) {
    throw new Error("Missing PKCE verifier. Please sign in again.");
  }
  const body = new URLSearchParams({
    grant_type: "authorization_code",
    client_id: authConfig.cognitoClientId,
    code,
    redirect_uri: authConfig.redirectUri,
    code_verifier: verifier,
  });
  const resp = await fetch(`${authConfig.cognitoDomain}/oauth2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || !data.id_token) {
    throw new Error(data.error_description || data.error || "Token exchange failed.");
  }
  sessionStorage.removeItem(PKCE_VERIFIER_KEY);
  sessionStorage.removeItem(OAUTH_STATE_KEY);
  return saveTokens(data);
}

async function refreshIdToken() {
  const tokens = getStoredTokens();
  if (!tokens || !tokens.refresh_token || !authConfig) {
    return null;
  }
  const body = new URLSearchParams({
    grant_type: "refresh_token",
    client_id: authConfig.cognitoClientId,
    refresh_token: tokens.refresh_token,
  });
  const resp = await fetch(`${authConfig.cognitoDomain}/oauth2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || !data.id_token) {
    clearTokens();
    return null;
  }
  const updated = saveTokens(data, tokens.refresh_token);
  return updated.id_token;
}

async function getValidIdToken(forceRefresh = false) {
  const tokens = getStoredTokens();
  if (!tokens || !tokens.id_token) return null;
  const nearExpiry = Date.now() >= (tokens.expires_at || 0) - 60000;
  if (forceRefresh || nearExpiry) {
    return await refreshIdToken();
  }
  return tokens.id_token;
}

async function apiFetch(path, options = {}, retried = false) {
  if (!apiBaseUrl) {
    throw new Error("API URL is not configured. Check config.json.");
  }
  const token = await getValidIdToken(retried);
  if (!token) {
    showAuthGate("Your session expired. Please sign in again.");
    throw new Error("Authentication required.");
  }

  const resp = await fetch(`${apiBaseUrl}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
      ...(options.headers || {}),
    },
  });

  if (resp.status === 401 && !retried) {
    const refreshed = await refreshIdToken();
    if (refreshed) {
      return apiFetch(path, options, true);
    }
    clearTokens();
    showAuthGate("Your session expired. Please sign in again.");
    throw new Error("Session expired. Please sign in again.");
  }

  const text = await resp.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { error: text || `HTTP ${resp.status}` };
  }

  if (!resp.ok) {
    const msg =
      data.error ||
      data.message ||
      (resp.status === 401 || resp.status === 403
        ? "Not authorized. Please sign in with an authorized Google account."
        : `Request failed with status ${resp.status}`);
    throw new Error(msg);
  }
  return data;
}

async function init() {
  try {
    const res = await fetch("./config.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const cfg = await res.json();
    apiBaseUrl = (cfg.apiUrl || "").replace(/\/+$/, "");
    if (!apiBaseUrl || !cfg.cognitoDomain || !cfg.cognitoClientId) {
      throw new Error("Missing API or Cognito fields in config.json");
    }
    authConfig = {
      cognitoDomain: cfg.cognitoDomain.replace(/\/+$/, ""),
      cognitoClientId: cfg.cognitoClientId,
      redirectUri: cfg.redirectUri || `${window.location.origin}/`,
    };

    const url = new URL(window.location.href);
    const oauthError = url.searchParams.get("error");
    const oauthErrorDesc = url.searchParams.get("error_description");
    const authCode = url.searchParams.get("code");
    const returnedState = url.searchParams.get("state");

    if (oauthError) {
      window.history.replaceState({}, document.title, window.location.pathname);
      els.apiStatus.classList.add("ready");
      els.apiStatusText.textContent = "Sign in required";
      showAuthGate(oauthErrorDesc || oauthError);
      return;
    }

    if (authCode) {
      const expectedState = sessionStorage.getItem(OAUTH_STATE_KEY);
      window.history.replaceState({}, document.title, window.location.pathname);
      if (expectedState && returnedState !== expectedState) {
        showAuthGate("OAuth state mismatch. Please try signing in again.");
        return;
      }
      await exchangeAuthCode(authCode);
    }

    const token = await getValidIdToken();
    if (!token) {
      els.apiStatus.classList.add("ready");
      els.apiStatusText.textContent = "Sign in required";
      showAuthGate();
      return;
    }

    showAuthenticatedUi(token);
    els.apiStatus.classList.add("ready");
    els.apiStatusText.textContent = "API Connected";
    await loadRecentJobs();
  } catch (err) {
    els.apiStatus.classList.add("error");
    els.apiStatusText.textContent = "Auth / Config Error";
    showAuthGate(`Initialization failed: ${err.message}`);
  }
}

function handleFileSelection(file) {
  clearError();
  if (!file) return;

  if (!["image/png", "image/jpeg"].includes(file.type)) {
    showError("Please upload a PNG or JPG image.");
    return;
  }
  if (file.size > MAX_IMAGE_BYTES) {
    showError("Image exceeds 6 MB limit. Please choose a smaller file.");
    return;
  }

  const reader = new FileReader();
  reader.onload = () => {
    const dataUrl = reader.result;
    selectedImage = {
      filename: file.name,
      base64: dataUrl,
    };
    els.imagePreview.src = dataUrl;
    els.imageName.textContent = `${file.name} (${(file.size / 1024).toFixed(0)} KB)`;
    els.dropPlaceholder.classList.add("hidden");
    els.imagePreviewWrap.classList.remove("hidden");
  };
  reader.readAsDataURL(file);
}

function clearSelectedImage() {
  selectedImage = null;
  els.imageInput.value = "";
  els.imagePreview.src = "";
  els.imagePreviewWrap.classList.add("hidden");
  els.dropPlaceholder.classList.remove("hidden");
}

async function enhancePrompt() {
  clearError();
  const prompt = els.userPrompt.value.trim();
  if (!prompt) {
    showError("Please enter a prompt idea first.");
    return;
  }

  els.enhanceBtn.disabled = true;
  els.enhanceBtn.textContent = "Enhancing with Claude…";
  try {
    const data = await apiFetch("/enhance-prompt", {
      method: "POST",
      body: JSON.stringify({ prompt }),
    });
    els.finalPrompt.value = data.enhanced_prompt || "";
  } catch (err) {
    showError(err.message);
  } finally {
    els.enhanceBtn.disabled = false;
    els.enhanceBtn.textContent = "Enhance with Claude";
  }
}

async function generateVideo() {
  clearError();
  const prompt = (els.finalPrompt.value || els.userPrompt.value).trim();
  if (!prompt) {
    showError("Please enter or enhance a prompt before generating a video.");
    return;
  }
  if (!els.finalPrompt.value.trim()) {
    els.finalPrompt.value = prompt;
  }

  els.generateBtn.disabled = true;
  els.generateBtn.textContent = "Starting SageMaker Job…";

  const payload = {
    prompt,
    instance_type: els.instanceType.value,
  };
  if (selectedImage) {
    payload.image_base64 = selectedImage.base64;
    payload.image_filename = selectedImage.filename;
  }

  try {
    const data = await apiFetch("/generate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    startTrackingJob(data.job_name);
    loadRecentJobs();
  } catch (err) {
    showError(err.message);
  } finally {
    els.generateBtn.disabled = false;
    els.generateBtn.textContent = "Generate Video";
  }
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function formatDuration(totalSeconds) {
  if (typeof totalSeconds !== "number" || Number.isNaN(totalSeconds)) return "—";
  const mins = Math.floor(totalSeconds / 60);
  const secs = totalSeconds % 60;
  return mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;
}

function formatMode(mode) {
  if (mode === "image-to-video") return "Image-to-Video";
  if (mode === "text-to-video") return "Text-to-Video";
  return "—";
}

function renderJobState(data) {
  els.emptyStage.classList.add("hidden");
  els.progressSection.classList.remove("hidden");
  els.activeJobName.textContent = data.job_name;
  els.jobMode.textContent = formatMode(data.mode);
  els.jobInstance.textContent = data.instance_type || "—";
  els.jobCreated.textContent = data.creation_time
    ? new Date(data.creation_time).toLocaleString()
    : "—";
  els.jobDuration.textContent = formatDuration(data.duration_seconds);

  if (data.prompt) {
    const promptChanged = els.jobPromptText.textContent !== data.prompt;
    els.jobPromptText.textContent = data.prompt;
    els.jobPromptWrap.classList.remove("hidden");
    if (promptChanged) {
      els.jobPromptText.classList.add("clamped");
      els.togglePromptBtn.textContent = "Show more";
    }
    const isLong = data.prompt.length > 220 || data.prompt.includes("\n");
    els.togglePromptBtn.classList.toggle("hidden", !isLong);
  } else {
    els.jobPromptText.textContent = "";
    els.jobPromptWrap.classList.add("hidden");
    els.togglePromptBtn.classList.add("hidden");
  }

  if (data.input_image_url) {
    if (els.jobInputImage.src !== data.input_image_url) {
      els.jobInputImage.src = data.input_image_url;
    }
    els.jobInputImageWrap.classList.remove("hidden");
  } else {
    els.jobInputImage.removeAttribute("src");
    els.jobInputImageWrap.classList.add("hidden");
  }

  setStatusBadge(data.status);

  const pct = typeof data.progress === "number" ? data.progress : 0;
  els.progressBarFill.style.width = `${pct}%`;
  els.progressPct.textContent = `${pct}%`;

  if (data.status === "Completed") {
    els.progressMessage.textContent = "Video generation completed!";
    stopPolling();
    if (data.video_url) {
      els.videoSection.classList.remove("hidden");
      if (els.videoPlayer.src !== data.video_url) {
        els.videoPlayer.src = data.video_url;
      }
      els.downloadLink.href = data.download_url || data.video_url;
      els.completedJobName.textContent = data.job_name;
    }
    loadRecentJobs();
  } else if (data.status === "Failed" || data.status === "Stopped") {
    els.progressMessage.textContent = data.failure_reason || `Processing job ${data.status}.`;
    els.videoSection.classList.add("hidden");
    stopPolling();
    showError(`Job ${data.status}: ${data.failure_reason || "Check SageMaker CloudWatch logs for details."}`);
    loadRecentJobs();
  } else {
    els.progressMessage.textContent = "SageMaker processing job is running (this may take several minutes)…";
    els.videoSection.classList.add("hidden");
  }
}

async function pollJobOnce(jobName) {
  try {
    const data = await apiFetch(`/jobs/${encodeURIComponent(jobName)}`);
    renderJobState(data);
  } catch (err) {
    showError(`Failed checking job status: ${err.message}`);
  }
}

function startTrackingJob(jobName) {
  stopPolling();
  clearError();
  activeJobId = jobName;
  updateActiveJobRowHighlight();
  els.emptyStage.classList.add("hidden");
  els.progressSection.classList.remove("hidden");
  els.videoSection.classList.add("hidden");
  els.videoPlayer.removeAttribute("src");
  els.activeJobName.textContent = jobName;
  els.jobMode.textContent = "—";
  els.jobInstance.textContent = "—";
  els.jobCreated.textContent = "—";
  els.jobDuration.textContent = "—";
  els.jobPromptText.textContent = "";
  els.jobPromptText.classList.add("clamped");
  els.togglePromptBtn.textContent = "Show more";
  els.jobPromptWrap.classList.add("hidden");
  els.jobInputImageWrap.classList.add("hidden");
  setStatusBadge("InProgress");
  els.progressBarFill.style.width = "5%";
  els.progressPct.textContent = "5%";
  els.progressMessage.textContent = "Checking job status…";

  pollJobOnce(jobName);
  pollTimer = setInterval(() => pollJobOnce(jobName), POLL_INTERVAL_MS);
}

function updateActiveJobRowHighlight() {
  for (const row of els.jobsList.querySelectorAll(".job-row")) {
    row.classList.toggle("active", row.dataset.jobName === activeJobId);
  }
}

async function loadRecentJobs() {
  try {
    const data = await apiFetch("/jobs");
    const jobs = data.jobs || [];
    if (!jobs.length) {
      els.jobsList.innerHTML = `<p class="muted">No video generation jobs yet.</p>`;
      return;
    }

    els.jobsList.innerHTML = "";
    for (const job of jobs) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "job-row";
      btn.dataset.jobName = job.job_name;
      if (job.job_name === activeJobId) {
        btn.classList.add("active");
      }

      const info = document.createElement("div");
      info.className = "job-row-info";

      if (job.prompt) {
        const promptEl = document.createElement("span");
        promptEl.className = "job-row-prompt";
        promptEl.textContent = job.prompt;
        promptEl.title = job.prompt;
        info.appendChild(promptEl);
      }

      const nameEl = document.createElement("span");
      nameEl.className = "job-row-name mono";
      nameEl.textContent = job.job_name;
      info.appendChild(nameEl);

      const timeEl = document.createElement("span");
      timeEl.className = "job-row-time";
      timeEl.textContent = job.creation_time
        ? new Date(job.creation_time).toLocaleString()
        : "";
      info.appendChild(timeEl);

      const badge = document.createElement("span");
      badge.className = `status-badge status-${job.status}`;
      badge.textContent = job.status;

      btn.appendChild(info);
      btn.appendChild(badge);
      btn.addEventListener("click", () => startTrackingJob(job.job_name));
      els.jobsList.appendChild(btn);
    }
  } catch (err) {
    els.jobsList.innerHTML = `<p class="muted">${err.message}</p>`;
  }
}

// Event bindings
els.googleSignInBtn.addEventListener("click", startGoogleSignIn);
els.signOutBtn.addEventListener("click", signOut);
els.enhanceBtn.addEventListener("click", enhancePrompt);
els.generateBtn.addEventListener("click", generateVideo);
els.refreshJobsBtn.addEventListener("click", loadRecentJobs);

els.togglePromptBtn.addEventListener("click", () => {
  const isClamped = els.jobPromptText.classList.toggle("clamped");
  els.togglePromptBtn.textContent = isClamped ? "Show more" : "Show less";
});

els.copyPromptBtn.addEventListener("click", async () => {
  const text = els.jobPromptText.textContent;
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    els.copyPromptBtn.textContent = "Copied!";
    setTimeout(() => {
      els.copyPromptBtn.textContent = "Copy";
    }, 1500);
  } catch {
    showError("Could not copy prompt to clipboard.");
  }
});

els.dropZone.addEventListener("click", (e) => {
  if (e.target === els.clearImageBtn) return;
  els.imageInput.click();
});
els.dropZone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    els.imageInput.click();
  }
});
els.imageInput.addEventListener("change", (e) => {
  handleFileSelection(e.target.files[0]);
});
els.dropZone.addEventListener("dragover", (e) => {
  e.preventDefault();
  els.dropZone.classList.add("dragover");
});
els.dropZone.addEventListener("dragleave", () => {
  els.dropZone.classList.remove("dragover");
});
els.dropZone.addEventListener("drop", (e) => {
  e.preventDefault();
  els.dropZone.classList.remove("dragover");
  handleFileSelection(e.dataTransfer.files[0]);
});
els.clearImageBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  clearSelectedImage();
});

init();
