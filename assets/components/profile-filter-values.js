const controls = new WeakMap();
const blankLabel = value => value === "" ? "(Blank)" : value;

export default function ({parentElement, data, setStateValue, setTriggerValue}) {
    let control = controls.get(parentElement);
    if (!control) {
        const label = parentElement.querySelector("label");
        const input = parentElement.querySelector("input");
        const clear = parentElement.querySelector(".clear");
        const toggle = parentElement.querySelector(".toggle");
        const popup = parentElement.querySelector(".popup");
        const options = parentElement.querySelector('[role="listbox"]');
        const status = parentElement.querySelector('[role="status"]');
        const id = crypto.randomUUID();
        input.id = label.htmlFor = `filter-${id}`;
        options.id = `${input.id}-options`;
        label.id = `${input.id}-label`;
        input.setAttribute("aria-controls", options.id);
        options.setAttribute("aria-labelledby", label.id);

        let selected = null;
        let rows = [];
        let more = false;
        let open = false;
        let offset = 0;
        let query = "";
        let active = -1;
        let sequence = 0;
        let pending = null;
        let timer;
        let bridge;

        function setActive(index) {
            active = index;
            for (const option of options.children) {
                option.classList.toggle("active", Number(option.dataset.index) === active);
            }
            if (rows[active] === undefined) {
                input.removeAttribute("aria-activedescendant");
            } else {
                const option = options.children[active];
                input.setAttribute("aria-activedescendant", option.id);
                option.scrollIntoView({block: "nearest"});
            }
        }

        function request(search, start) {
            pending = `${id}:${++sequence}`;
            status.textContent = "Loading values…";
            bridge.trigger("request", {id: pending, search, offset: start});
        }

        function addOptions(values) {
            const fragment = document.createDocumentFragment();
            for (const value of values) {
                const index = rows.push(value) - 1;
                const option = document.createElement("div");
                option.id = `${options.id}-${index}`;
                option.dataset.index = index;
                option.setAttribute("role", "option");
                option.setAttribute("aria-selected", String(value === selected));
                option.textContent = blankLabel(value);
                fragment.append(option);
            }
            options.append(fragment);
        }

        function showInitial() {
            options.replaceChildren();
            rows = [];
            addOptions(bridge.data.initial);
            more = bridge.data.initialMore;
            offset = rows.length;
            setActive(-1);
            status.textContent = rows.length ? "" : (bridge.data.emptyMessage || "No matching values");
        }

        function close() {
            clearTimeout(timer);
            timer = undefined;
            pending = null;
            open = false;
            popup.hidden = true;
            input.setAttribute("aria-expanded", "false");
            setActive(-1);
            input.value = selected === null ? "" : blankLabel(selected);
        }

        function expand() {
            if (open) return;
            input.value = query = "";
            open = true;
            popup.hidden = false;
            popup.scrollTop = 0;
            input.setAttribute("aria-expanded", "true");
            showInitial();
        }

        function choose(value) {
            selected = value;
            clear.hidden = value === null;
            close();
            bridge.state("value", value);
        }

        function loadNext() {
            if (open && more && !pending && !timer) request(query, offset);
        }

        input.addEventListener("click", expand);
        input.addEventListener("input", () => {
            const typed = input.value;
            expand();
            input.value = query = typed;
            clearTimeout(timer);
            pending = null;
            if (!query) {
                timer = undefined;
                showInitial();
                return;
            }
            rows = [];
            more = false;
            offset = 0;
            options.replaceChildren();
            setActive(-1);
            status.textContent = "Loading values…";
            timer = setTimeout(() => {
                timer = undefined;
                request(query, 0);
            }, 180);
        });
        input.addEventListener("keydown", event => {
            if (event.key === "Escape" && open) {
                event.preventDefault();
                close();
            } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                expand();
                if (event.key === "ArrowDown" && active >= rows.length - 2) loadNext();
                if (rows.length) setActive(Math.max(0, Math.min(rows.length - 1, active + (event.key === "ArrowDown" ? 1 : -1))));
            } else if (event.key === "Enter") {
                event.preventDefault();
                if (!open) expand();
                else if (active >= 0) choose(rows[active]);
            }
        });
        popup.addEventListener("scroll", () => {
            if (popup.scrollTop + popup.clientHeight >= popup.scrollHeight - 60) loadNext();
        });
        popup.addEventListener("pointerdown", event => event.preventDefault());
        options.addEventListener("click", event => {
            const option = event.target.closest('[role="option"]');
            if (option) choose(rows[Number(option.dataset.index)]);
        });
        clear.addEventListener("pointerdown", event => event.preventDefault());
        clear.addEventListener("click", () => choose(null));
        toggle.addEventListener("pointerdown", event => event.preventDefault());
        toggle.addEventListener("click", () => {
            input.focus();
            if (open) close();
            else expand();
        });
        parentElement.addEventListener("focusout", event => {
            if (!parentElement.contains(event.relatedTarget)) close();
        });

        control = (next, state, trigger) => {
            bridge = {data: next, state, trigger};
            label.textContent = next.label;
            input.placeholder = next.placeholder || "Choose a filter value";
            input.maxLength = next.maxLength || 32767;
            toggle.setAttribute("aria-label", `Open or close ${next.label} options`);
            clear.setAttribute("aria-label", `Clear ${next.label}`);
            if (!open) {
                selected = next.value;
                clear.hidden = selected === null;
                input.value = selected === null ? "" : blankLabel(selected);
            }
            if (!open || !pending || next.response?.id !== pending) return;
            pending = null;
            addOptions(next.response.values);
            more = next.response.more;
            offset = rows.length;
            status.textContent = rows.length ? "" : (next.emptyMessage || "No matching values");
        };
        controls.set(parentElement, control);
    }
    control(data, setStateValue, setTriggerValue);
}
