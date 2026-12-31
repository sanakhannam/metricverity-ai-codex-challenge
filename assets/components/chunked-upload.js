const transfers = new WeakMap();

export default function ({ data, parentElement, setTriggerValue }) {
    const input = parentElement.querySelector("input");
    const trigger = parentElement.querySelector("[data-upload-trigger]");
    const status = parentElement.querySelector("[role=status]");
    let transfer = transfers.get(parentElement);
    if (!transfer || transfer.token !== data.token) {
        transfer = { token: data.token, file: null, sent: -1, finished: false };
        transfers.set(parentElement, transfer);
        input.value = "";
    }
    const current = transfer;
    input.disabled = Boolean(current.file);
    if (trigger) {
        trigger.disabled = input.disabled;
        trigger.onclick = () => input.click();
    }
    status.textContent = data.error || (data.size
        ? `${data.received.toLocaleString()} of ${data.size.toLocaleString()} bytes received.` : "");
    input.onchange = () => {
        current.file = input.files[0];
        if (!current.file) return;
        input.disabled = true;
        if (trigger) trigger.disabled = true;
        status.textContent = "Preparing transfer…";
        setTriggerValue("packet", {
            action: "start", token: data.token, name: current.file.name, size: current.file.size,
        });
    };
    if (!current.file || !data.size || current.finished || current.sent === data.received) return;
    if (data.received === data.size) {
        current.finished = true;
        status.textContent = "Transfer complete. Validating and staging records…";
        setTriggerValue("packet", { action: "finish", token: data.token });
        return;
    }

    current.sent = data.received;
    async function sendChunk() {
        const slice = current.file.slice(data.received, data.received + data.chunkBytes);
        const bytes = new Uint8Array(await slice.arrayBuffer());
        const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
        const checksum = Array.from(hash, byte => byte.toString(16).padStart(2, "0")).join("");
        const parts = [];
        for (let start = 0; start < bytes.length; start += 8192) {
            parts.push(String.fromCharCode(...bytes.subarray(start, start + 8192)));
        }
        if (transfers.get(parentElement) !== current || !input.isConnected) return;
        setTriggerValue("packet", {
            action: "chunk", token: data.token, offset: data.received, data: btoa(parts.join("")), sha256: checksum,
        });
    }
    sendChunk().catch(() => {
        status.textContent = "The browser could not read the file. Cancel and select it again.";
    });
}
