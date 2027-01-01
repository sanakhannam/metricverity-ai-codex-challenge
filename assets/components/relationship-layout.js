export default function ({parentElement, data, setTriggerValue}) {
    const root = parentElement.querySelector(".mv-layout-root");
    const previous = root.querySelector(".mv-model-canvas");
    const scroll = previous ? [previous.scrollLeft, previous.scrollTop] : [0, 0];
    root.innerHTML = data.diagram;
    const viewport = root.querySelector(".mv-model-canvas");
    const plane = viewport.firstElementChild;
    const cards = new Map([...plane.querySelectorAll("article[data-table]")].map(card => [card.dataset.table, card]));
    const edges = [...plane.querySelectorAll("[data-reference-table]")];
    const primary = cards.get("primary");

    const refresh = () => {
        let width = 1200;
        let height = 0;
        for (const card of cards.values()) {
            width = Math.max(width, card.offsetLeft + card.offsetWidth + 110);
            height = Math.max(height, card.offsetTop + card.offsetHeight + 16);
        }
        plane.style.width = `${width}px`;
        plane.style.height = `${height}px`;
        for (const edge of edges) {
            const reference = cards.get(edge.dataset.referenceTable);
            const x1 = primary.offsetLeft + 249;
            const x2 = reference.offsetLeft;
            const y1 = primary.offsetTop + Number(edge.dataset.sourceOffset);
            const y2 = reference.offsetTop + Number(edge.dataset.referenceOffset);
            const [line, first, second] = edge.children;
            Object.assign(line.style, {left: `${x1}px`, top: `${y1}px`,
                width: `${Math.hypot(x2 - x1, y2 - y1)}px`,
                transform: `rotate(${Math.atan2(y2 - y1, x2 - x1)}rad)`});
            Object.assign(first.style, {left: `${x1 + 6}px`, top: `${y1 - 15}px`});
            Object.assign(second.style, {left: `${x2 - 13}px`, top: `${y2 - 15}px`});
        }
        for (const link of plane.querySelectorAll(".mv-model-self-link")) {
            link.style.left = `${primary.offsetLeft + 249}px`;
            link.style.top = `${primary.offsetTop + Number(link.dataset.topOffset)}px`;
        }
    };

    // Ordinary vertical wheel gestures scroll the workspace. Shift+wheel or
    // horizontal gestures, scrollbars, touch and keyboard can pan the diagram.
    viewport.addEventListener("wheel", event => {
        if (event.shiftKey || event.ctrlKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY) ||
                viewport.scrollHeight <= viewport.clientHeight) return;
        const main = viewport.closest('[data-testid="stMain"]');
        if (!main) return;
        event.preventDefault();
        const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? main.clientHeight : 1;
        main.scrollTop += event.deltaY * unit;
    }, {passive: false});

    const place = (card, x, y) => {
        card.style.left = `${Math.max(0, Math.min(data.limit, Math.round(x)))}px`;
        card.style.top = `${Math.max(0, Math.min(data.limit, Math.round(y)))}px`;
        refresh();
    };
    const save = card => setTriggerValue("move", {
        token: data.token, table: card.dataset.table, point: [card.offsetLeft, card.offsetTop],
    });

    for (const card of cards.values()) {
        const header = card.querySelector("header");
        header.tabIndex = 0;
        header.setAttribute("aria-label", `Move ${header.textContent}`);
        header.setAttribute("aria-description", "Drag the header or use the arrow keys to move this table.");
        header.addEventListener("pointerdown", event => {
            if (event.button !== 0) return;
            event.preventDefault();
            header.focus({preventScroll: true});
            header.setPointerCapture(event.pointerId);
            const x = card.offsetLeft;
            const y = card.offsetTop;
            const startX = event.clientX + viewport.scrollLeft;
            const startY = event.clientY + viewport.scrollTop;
            const move = pointer => place(card, x + pointer.clientX + viewport.scrollLeft - startX,
                y + pointer.clientY + viewport.scrollTop - startY);
            const finish = pointer => {
                header.removeEventListener("pointermove", move);
                header.removeEventListener("pointerup", finish);
                header.removeEventListener("pointercancel", finish);
                if (pointer.type === "pointercancel") place(card, x, y);
                else if (x !== card.offsetLeft || y !== card.offsetTop) save(card);
            };
            header.addEventListener("pointermove", move);
            header.addEventListener("pointerup", finish);
            header.addEventListener("pointercancel", finish);
        });
        header.addEventListener("keydown", event => {
            const direction = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[event.key];
            if (!direction) return;
            event.preventDefault();
            place(card, card.offsetLeft + direction[0] * 24, card.offsetTop + direction[1] * 24);
        });
        header.addEventListener("keyup", event => {
            if (event.key.startsWith("Arrow")) save(card);
        });
    }
    refresh();
    [viewport.scrollLeft, viewport.scrollTop] = scroll;
}
