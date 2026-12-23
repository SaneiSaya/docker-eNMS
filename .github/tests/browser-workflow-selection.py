"""Exercise the real builder and bundled vis canvas without a backend."""
from pathlib import Path
import mimetypes
import os

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[2] / "eNMS/static"
HTML = """<!DOCTYPE html>
<style>
  body { min-height: 95vh; }
  #builder { width: 480px; height: 360px; margin: 30px; }
  #contextMenu { display: none; }
</style>
<select id="current-workflow"></select>
<div id="builder"></div>
<div id="contextMenu"><a class="menu-entry global">Create workflow</a><a class="menu-entry node-selection">Edit workflow</a></div>
<script src="/lib/jquery/jquery.min.js"></script>
<script src="/lib/datatables/jquery.dataTables.min.js"></script>
<script src="/lib/vis/vis.min.js"></script>
<script>
  Object.assign(window, {
    page: "selection_fixture", linkPath: null, linkRuntime: null,
    user: {theme: "default", zoom_sensitivity: 1}, theme: {},
    visualization: {"Network Builder": {}}, eNMS: {}, action: {}, parameters: {}, csrf_token: 'fixture',
    NProgress: {start() {}, done() {}},
  });
  $.fn.selectpicker = $.fn.tooltip = function() { return this; };
  $.jstree = {plugins: {}};
</script>
<script type="module">
  import { configureGraph, updateBuilderBindings } from "/js/builder.js";
  window.mount = () => configureGraph(
    {id: 1, type: "workflow", labels: {}, scoped_name: "Fixture"},
    {nodes: [{id: 1, x: -75, y: -30, label: "First"},
             {id: 2, x: 35, y: 30, label: "Second"},
             {id: 3, x: 130, y: 85, label: "Outside"}], edges: []},
    {physics: false, interaction: {multiselect: true}}
  );
  window.graph = mount();
  updateBuilderBindings({});
  const strokeRect = CanvasRenderingContext2D.prototype.strokeRect;
  window.rectangles = 0;
  window.rectangleVisible = false;
  graph.on("beforeDrawing", () => { window.rectangleVisible = false; });
  CanvasRenderingContext2D.prototype.strokeRect = function(...args) {
    if (this.strokeStyle === "rgba(78, 146, 237, 0.75)") {
      window.rectangles++;
      window.rectangleVisible = true;
    }
    return strokeRect.apply(this, args);
  };
</script>"""


def serve(route):
    relative = route.request.url.removeprefix("http://enms.test/")
    if not relative:
        return route.fulfill(content_type="text/html", body=HTML)
    if relative == "save_positions/workflow/1":
        return route.fulfill(json=True)
    path = STATIC / relative
    if path.is_file():
        return route.fulfill(path=path, content_type=mimetypes.guess_type(path)[0])
    return route.fulfill(status=204, body="")


with sync_playwright() as driver:
    binary = os.environ.get("ENMS_CHROME_BIN")
    browser = driver.chromium.launch(
        **({"executable_path": binary} if binary else {"channel": "chrome"})
    )
    page = browser.new_page(viewport={"width": 800, "height": 650})
    errors = []
    page.on("pageerror", lambda error: errors.append(error.stack))
    page.route("http://enms.test/**", serve)
    page.goto("http://enms.test/")
    assert not errors, errors
    page.wait_for_function("window.graph")
    mouse = page.mouse

    def point(x, y):
        result = page.evaluate("""([x,y]) => {
          const bounds = document.querySelector("#builder").getBoundingClientRect();
          const point = graph.canvasToDOM({x,y});
          return [bounds.x + point.x, bounds.y + point.y];
        }""", [x, y])
        return tuple(result)

    def draws_rectangle():
        return page.evaluate("""() => {
          const before = rectangles;
          graph.redraw();
          return rectangles > before;
        }""")

    def selected():
        return sorted(page.evaluate("graph.getSelectedNodes()"))

    def begin():
        mouse.move(*point(-115, -65))
        mouse.down(button="right")
        mouse.move(*point(75, 65), steps=4)
        assert draws_rectangle(), "right drag did not draw its selection rectangle"

    # Releasing outside the canvas used to leave the rectangle on screen.
    begin()
    mouse.move(560, point(75, 65)[1])
    mouse.up(button="right")
    assert not page.evaluate("rectangleVisible"), "outside release left the rectangle painted"
    mouse.move(*point(80, 70))
    assert not draws_rectangle(), "moving after release redrew the rectangle"

    begin()
    mouse.up(button="right")
    assert not page.evaluate("rectangleVisible")
    assert not draws_rectangle()
    assert selected() == [1, 2]
    assert not page.locator("#contextMenu").is_visible()

    for cancel in (
        lambda: page.keyboard.press("Escape"),
        lambda: page.dispatch_event("#builder canvas", "pointercancel", {"pointerType": "mouse"}),
        lambda: page.evaluate("window.dispatchEvent(new Event('blur'))"),
        lambda: page.dispatch_event("#builder canvas", "mousemove", {"buttons": 1}),
        lambda: page.dispatch_event("#builder canvas", "contextmenu", {"button": 0}),
        lambda: page.dispatch_event("body", "contextmenu", {"button": 0}),
    ):
        begin()
        cancel()
        assert not draws_rectangle(), "cancellation left the rectangle active"
        mouse.move(*point(105, 75))
        mouse.up(button="right")
        assert selected() == [1, 2], "cancel committed a selection"
        mouse.click(600, 500)  # Dismiss the menu if this cancellation opened one.

    mouse.click(*point(130, 85), button="right")
    assert page.locator("#contextMenu").is_visible(), "right-click did not open the menu"
    assert not draws_rectangle()
    mouse.click(600, 500)
    assert not page.locator("#contextMenu").is_visible()

    mouse.click(*point(-75, -30))
    assert selected() == [1]
    page.keyboard.down("Control")
    mouse.click(*point(35, 30))
    page.keyboard.up("Control")
    assert selected() == [1, 2], "normal multi-select failed"
    mouse.move(*point(-75, -30))
    mouse.down()
    mouse.move(*point(-45, -10), steps=6)
    with page.expect_response("**/save_positions/workflow/1") as save:
        mouse.up()
    assert save.value.ok
    assert page.evaluate("graph.getPositions(1)[1].x") != -75, "node did not move"

    # Switching workflows must not leave stale listeners behind.
    begin()
    page.evaluate("window.graph = mount()")
    mouse.up(button="right")
    assert not draws_rectangle()
    assert selected() == []
    begin()
    mouse.up(button="right")
    assert selected() == [1, 2]
    assert not errors, errors
    print("Workflow selection browser regression checks passed")
