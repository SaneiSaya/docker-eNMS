// Workflow-only selection: leave ordinary pointer gestures to vis-network.
export function bindWorkflowCanvasSelection(container, graph, nodes, canSelect) {
  const canvas = container.querySelector("canvas");
  const listeners = new AbortController();
  const options = { capture: true, signal: listeners.signal };
  let gesture;

  const position = (event) => {
    const bounds = canvas.getBoundingClientRect();
    return { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
  };
  const stop = () => {
    if (!gesture) return;
    const { id } = gesture;
    gesture = undefined;
    if (canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
    graph.redraw();
  };
  const consume = (event) => {
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  const moved = ({ start, end }) => Math.hypot(end.x - start.x, end.y - start.y) >= 4;

  container.addEventListener("pointerdown", (event) => {
    if (!event.isPrimary || event.pointerType !== "mouse") return;
    if (event.button !== 0) {
      stop();
      return;
    }
    if (!event.shiftKey || event.target !== canvas || !canSelect()) return;
    const start = position(event);
    gesture = { id: event.pointerId, start, end: start };
    canvas.setPointerCapture(event.pointerId);
    // Prevent both vis-network's pointer handler and compatibility mouse events.
    consume(event);
  }, options);

  window.addEventListener("pointermove", (event) => {
    if (gesture?.id !== event.pointerId) return;
    consume(event);
    if (!(event.buttons & 1)) {
      stop();
      return;
    }
    gesture.end = position(event);
    graph.redraw();
  }, options);

  window.addEventListener("pointerup", (event) => {
    if (gesture?.id !== event.pointerId || event.button !== 0) return;
    consume(event);
    const selection = { ...gesture, end: position(event) };
    stop();
    if (!moved(selection)) return;
    const start = graph.DOMtoCanvas(selection.start);
    const end = graph.DOMtoCanvas(selection.end);
    const ids = nodes.getIds();
    const locations = graph.getPositions(ids);
    graph.selectNodes(ids.filter((id) => {
      const point = locations[id];
      return point && point.x >= Math.min(start.x, end.x) &&
        point.x <= Math.max(start.x, end.x) && point.y >= Math.min(start.y, end.y) &&
        point.y <= Math.max(start.y, end.y);
    }));
  }, options);

  const cancelPointer = (event) => {
    if (gesture?.id === event.pointerId) stop();
  };
  window.addEventListener("pointercancel", cancelPointer, options);
  canvas.addEventListener("lostpointercapture", cancelPointer, options);
  window.addEventListener("blur", stop, options);
  window.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !gesture) return;
    consume(event);
    stop();
  }, options);

  const draw = (context) => {
    if (!gesture || !moved(gesture)) return;
    const start = graph.DOMtoCanvas(gesture.start);
    const end = graph.DOMtoCanvas(gesture.end);
    context.save();
    context.strokeStyle = "#4e92ed";
    context.fillStyle = "rgba(151, 194, 252, 0.3)";
    context.setLineDash([5]);
    context.fillRect(start.x, start.y, end.x - start.x, end.y - start.y);
    context.strokeRect(start.x, start.y, end.x - start.x, end.y - start.y);
    context.restore();
  };
  graph.on("afterDrawing", draw);

  return () => {
    listeners.abort();
    graph.off("afterDrawing", draw);
    stop();
  };
}
