const transfers = new WeakMap();

export default function ({ data, parentElement, setTriggerValue }) {
    const save = parentElement.querySelector("[data-save]");
    const cancel = parentElement.querySelector("[data-cancel]");
    const status = parentElement.querySelector("[role=status]");
    let state = transfers.get(parentElement);
    if (!state || state.token !== data.token) {
        if (state) {
            state.cancelled = true;
            if (state.writer) void state.writer.abort().catch(() => {});
        }
        state = { token: data.token, offset: 0, parts: [], started: false };
        transfers.set(parentElement, state);
    }
    const send = (action, fields = {}) => setTriggerValue("packet", { action, token: state.token, ...fields });
    const disk = typeof window.showSaveFilePicker === "function";
    const tooLarge = !disk && data.size > data.limit;
    save.textContent = `Download ${data.name}`;
    save.disabled = tooLarge || state.started || Boolean(data.status);
    cancel.hidden = state.finished || state.cancelled || Boolean(data.status);

    async function stop(message, notify) {
        if (state.finished || state.committing) return;
        state.cancelled = true;
        state.parts = [];
        status.textContent = message;
        if (notify) send("cancel");
        if (state.writer) await state.writer.abort().catch(() => {});
    }
    cancel.onclick = () => stop("Download cancelled.", true);
    if (tooLarge) {
        status.textContent = `This file is ${data.size.toLocaleString()} bytes. This browser can download up to 32 MiB here. Use a browser with direct-to-disk saving or the local launcher.`;
    }
    if (data.status) {
        if (!state.cancelled) void stop(data.status, false);
        return;
    }
    save.onclick = async () => {
        if (state.started || tooLarge || state.cancelled) return;
        state.started = true;
        save.disabled = true;
        try {
            if (disk) {
                try {
                    const handle = await window.showSaveFilePicker({ suggestedName: data.name });
                    state.writer = await handle.createWritable();
                } catch (error) {
                    if (!["SecurityError", "NotSupportedError"].includes(error.name)) throw error;
                    if (data.size > data.limit) {
                        await stop("Direct-to-disk saving is unavailable here. Files above 32 MiB require it or the local launcher.", true);
                        return;
                    }
                }
                if (state.cancelled) {
                    if (state.writer) await state.writer.abort();
                    return;
                }
            }
            send("start", { mode: state.writer ? "disk" : "blob" });
        } catch {
            await stop("The file could not be opened for saving. Prepare the download again.", true);
        }
    };
    async function receive() {
        if (!state.started || state.cancelled || state.finished || state.processing) return;
        state.processing = true;
        try {
            if (data.complete) {
                if (state.offset !== data.size) throw new Error("Incorrect file size");
                state.committing = true;
                cancel.hidden = true;
                if (state.writer) {
                    await state.writer.close();
                } else {
                    const url = URL.createObjectURL(new Blob(state.parts));
                    const link = document.createElement("a");
                    link.href = url;
                    link.download = data.name;
                    link.click();
                    setTimeout(() => URL.revokeObjectURL(url), 1000);
                    state.parts = [];
                }
                state.finished = true;
                cancel.hidden = true;
                status.textContent = "Download complete.";
            } else if (data.bytes && data.offset >= state.offset) {
                if (data.offset !== state.offset) throw new Error("Incorrect chunk offset");
                const bytes = Uint8Array.from(atob(data.bytes), char => char.charCodeAt(0));
                if (bytes.length !== Math.min(1048576, data.size - state.offset)) throw new Error("Incorrect chunk size");
                const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
                const hex = Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("");
                if (hex !== data.sha256) throw new Error("Incorrect checksum");
                if (state.cancelled) return;
                if (state.writer) await state.writer.write(bytes);
                else state.parts.push(bytes);
                if (state.cancelled) return;
                state.offset += bytes.length;
                status.textContent = `${state.offset.toLocaleString()} of ${data.size.toLocaleString()} bytes received.`;
                send("ack", { offset: state.offset });
            }
        } catch {
            state.committing = false;
            if (!state.cancelled) {
                await stop("Download interrupted or failed verification. Prepare the file again.", true);
            }
        } finally {
            state.processing = false;
        }
    }

    void receive();
    return () => queueMicrotask(() => {
        if (!save.isConnected) void stop("", false);
    });
}
