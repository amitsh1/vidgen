const MAX_IMAGE_BYTES = 6 * 1024 * 1024; // 6 MB (safe for API Gateway 10 MB limit after base64)
const POLL_INTERVAL_MS = 10000;

let apiBaseUrl = "";
let selectedImage = null; // { filename, base64 }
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

function renderJobState(data) {
  els.emptyStage.classList.add("hidden");
  els.progressSection.classList.remove("hidden");
  els.activeJobName.textContent = data.instance_type
    ? `${data.job_name} (${data.instance_type})`
    : data.job_name;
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
    els.progressMessage.textContent = "SageMaker processing job is running (this may take up to an hour)…";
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
  els.emptyStage.classList.add("hidden");
  els.progressSection.classList.remove("hidden");
  els.videoSection.classList.add("hidden");
  els.activeJobName.textContent = jobName;
  setStatusBadge("InProgress");
  els.progressBarFill.style.width = "5%";
  els.progressPct.textContent = "5%";
  els.progressMessage.textContent = "Checking job status…";

  pollJobOnce(jobName);
  pollTimer = setInterval(() => pollJobOnce(jobName), POLL_INTERVAL_MS);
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
      const created = job.creation_time
        ? new Date(job.creation_time).toLocaleString()
        : "";
      btn.innerHTML = `
        <div class="job-row-info">
          <span class="job-row-name mono">${job.job_name}</span>
          <span class="job-row-time">${created}</span>
        </div>
        <span class="status-badge status-${job.status}">${job.status}</span>
      `;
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
