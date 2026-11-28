function setMode(mode) {
    const provider = document.getElementById("provider");
    if (mode === "image-to-video" && provider && provider.value === "creao") {
        provider.value = "local";
        alert("Creao image-to-video uploads are not configured yet. Local image rendering is active.");
    }
    document.getElementById("mode").value = mode;
    document.getElementById("image-field").hidden = mode !== "image-to-video";
    document.getElementById("image").required = mode === "image-to-video";

    document.querySelectorAll(".mode-button").forEach((button) => {
        button.classList.toggle("active", button.dataset.mode === mode);
    });
}

async function createVideo(event) {
    event.preventDefault();

    const result = document.getElementById("result");
    const submitButton = document.getElementById("submit-button");
    const formData = new FormData();
    const mode = document.getElementById("mode").value;

    formData.append("prompt", document.getElementById("prompt").value.trim());
    formData.append("mode", mode);
    formData.append("provider", document.getElementById("provider").value);
    formData.append("duration", document.getElementById("duration").value);
    formData.append("language", document.getElementById("language").value);
    formData.append("character", document.getElementById("character").value.trim());
    formData.append("scenes", document.getElementById("scenes").value.trim());
    formData.append("music", document.getElementById("music").checked);
    formData.append("voiceover", document.getElementById("voiceover").checked);
    formData.append("subtitles", document.getElementById("subtitles").checked);

    const image = document.getElementById("image").files[0];
    if (image) {
        formData.append("image", image);
    }

    submitButton.disabled = true;
    result.innerHTML = '<div class="loading"><div class="loader"></div><h2>Rendering locally</h2><p>No external AI service is being used.</p></div>';

    try {
        const response = await fetch("http://127.0.0.1:8000/create-video", {
            method: "POST",
            body: formData
        });
        const data = await response.json();

        if (!response.ok) {
            throw new Error(data.detail || "Video generation failed.");
        }

        const videoUrl = `http://127.0.0.1:8000${data.video_url}?t=${Date.now()}`;
        const subtitleLink = data.subtitle_url
            ? `<a class="open-video" href="http://127.0.0.1:8000${data.subtitle_url}" target="_blank" rel="noopener">Download subtitles</a>`
            : "";
        result.innerHTML = `
            <section class="video-result">
                <h2>Video ready</h2>
                <p>${escapeHtml(data.prompt)}</p>
                <video controls playsinline>
                    <source src="${videoUrl}" type="video/mp4">
                    Your browser does not support video playback.
                </video>
                <a class="open-video" href="${videoUrl}" target="_blank" rel="noopener">Open video</a>
                ${subtitleLink}
            </section>`;
    } catch (error) {
        result.innerHTML = `<div class="error-box"><h2>Could not create video</h2><p>${escapeHtml(error.message)}</p></div>`;
    } finally {
        submitButton.disabled = false;
    }
}

function escapeHtml(text) {
    const element = document.createElement("div");
    element.textContent = text;
    return element.innerHTML;
}