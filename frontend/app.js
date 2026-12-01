const MAX_IMAGE_BYTES = 6 * 1024 * 1024; // 6 MB (safe for API Gateway 10 MB limit after base64)
const POLL_INTERVAL_MS = 10000;

let apiBaseUrl = "";
let selectedImage = null; // { filename, base64 }
let activeJobId = null;
let pollTimer = null;

const els = {
  apiStatus: document.getElementById("apiStatus"),
  apiStatusText: document.getElementById("apiStatusText"),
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

async function apiFetch(path, options = {}) {
  if (!apiBaseUrl) {
    throw new Error("API URL is not configured. Check config.json.");
  }
  const resp = await fetch(`${apiBaseUrl}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });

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
      (resp.status === 403
        ? "Access denied (403). Verify your current IP is included in allowed_ips."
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
    if (!apiBaseUrl) throw new Error("Missing apiUrl in config.json");

    els.apiStatus.classList.add("ready");
    els.apiStatusText.textContent = "API Connected";
    await loadRecentJobs();
  } catch (err) {
    els.apiStatus.classList.add("error");
    els.apiStatusText.textContent = "API Config Error";
    showError(`Failed to load API configuration: ${err.message}`);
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
