"""Exercise real mouse gestures against the shipped vis-network in Chrome."""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright


STATIC = Path("eNMS/static")
ORIGIN = "http://workflow-canvas.test/"
HTML = """
<!doctype html>
<style>#builder { width: 600px; height: 400px; margin: 20px; }</style>
<div id="builder"></div>
<script src="vis.js"></script>
<script type="module">
  import { bindWorkflowCanvasSelection } from "./selection.js";
  const container = document.querySelector("#builder");
  const nodes = new vis.DataSet([
    { id: 1, x: -100, y: 0, label: "First" },
    { id: 2, x: 100, y: 0, label: "Second" },
  ]);
  const graph = new vis.Network(container, { nodes, edges: [] }, {
    physics: false,
    interaction: { multiselect: true },
  });
  graph.moveTo({ position: {x: 0, y: 0}, scale: 1 });
  const original = CanvasRenderingContext2D.prototype.strokeRect;
  window.rectangles = 0;
  CanvasRenderingContext2D.prototype.strokeRect = function(...args) {
    window.rectangles++;
    return original.apply(this, args);
  };
  window.contextMenus = 0;
  graph.on("oncontext", (event) => {
    event.event.preventDefault();
    window.contextMenus++;
  });
  window.dispose = bindWorkflowCanvasSelection(container, graph, nodes, () => true);
  window.graph = graph;
</script>
"""


def browser():
    with sync_playwright() as driver:
        executable = os.environ.get("ENMS_CHROMIUM")
        chrome = driver.chromium.launch(
            **({"executable_path": executable} if executable else {"channel": "chrome"})
        )
        page = chrome.new_page(viewport={"width": 900, "height": 650})
        sources = {
            ORIGIN: (HTML, "text/html"),
            ORIGIN + "vis.js": ((STATIC / "lib/vis/vis.min.js").read_text(), "text/javascript"),
            ORIGIN + "selection.js": (
                (STATIC / "js/workflowCanvasSelection.js").read_text(), "text/javascript"
            ),
        }

        def serve(route):
            body, content_type = sources[route.request.url]
            route.fulfill(body=body, content_type=content_type)

        page.route(ORIGIN + "**", serve)
        page.goto(ORIGIN)
        page.wait_for_function("!!window.graph")
        mouse = page.mouse

        def canvas_xy(x, y):
            return page.evaluate(
                """([x,y]) => {
                    const rect = document.querySelector('canvas').getBoundingClientRect();
                    const pos = graph.canvasToDOM({x, y});
                    return [rect.left + pos.x, rect.top + pos.y];
                }""",
                [x, y],
            )

        first = canvas_xy(-100, 0)
        mouse.click(*first)
        assert page.evaluate("graph.getSelectedNodes()") == [1]
        mouse.move(*first)
        mouse.down()
        mouse.move(first[0] + 35, first[1] + 15, steps=5)
        mouse.up()
        assert page.evaluate("graph.getPosition(1).x") > -85

        # Right-click, then a right press released outside, must not latch selection.
        mouse.click(*canvas_xy(0, -120), button="right")
        assert page.evaluate("contextMenus") == 1
        mouse.move(*canvas_xy(0, -120))
        mouse.down(button="right")
        mouse.move(800, 500, steps=5)
        mouse.up(button="right")
        before = page.evaluate("graph.getViewPosition()")
        mouse.move(*canvas_xy(0, -120))
        mouse.down()
        mouse.move(*canvas_xy(55, -75), steps=6)
        mouse.up()
        assert page.evaluate("graph.getViewPosition()") != before
        assert page.evaluate("rectangles") == 0

        # Drag backwards to enclose both nodes, then ensure the preview is gone.
        mouse.move(*canvas_xy(170, 60))
        page.keyboard.down("Shift")
        mouse.down()
        mouse.move(*canvas_xy(-170, -60), steps=8)
        page.wait_for_function("rectangles > 0")
        mouse.up()
        page.keyboard.up("Shift")
        assert sorted(page.evaluate("graph.getSelectedNodes()")) == [1, 2]

        def no_redraw_rectangle():
            assert page.evaluate("() => { rectangles = 0; graph.redraw(); return rectangles; }") == 0

        no_redraw_rectangle()
        mouse.move(*canvas_xy(-170, -60))
        page.keyboard.down("Shift")
        mouse.down()
        mouse.move(*canvas_xy(0, 60), steps=7)
        page.wait_for_function("rectangles > 0")
        page.keyboard.press("Escape")
        mouse.up()
        page.keyboard.up("Shift")
        assert sorted(page.evaluate("graph.getSelectedNodes()")) == [1, 2]
        no_redraw_rectangle()

        # Capture delivers release even when the pointer leaves the canvas.
        mouse.move(*canvas_xy(0, -100))
        page.keyboard.down("Shift")
        mouse.down()
        mouse.move(835, 550, steps=6)
        mouse.up()
        page.keyboard.up("Shift")
        no_redraw_rectangle()

        scale = page.evaluate("graph.getScale()")
        mouse.move(*canvas_xy(0, 0))
        mouse.wheel(0, -120)
        page.wait_for_function("previous => graph.getScale() > previous", arg=scale)
        page.evaluate("dispose()")
        no_redraw_rectangle()
        chrome.close()


if __name__ == "__main__":
    browser()
