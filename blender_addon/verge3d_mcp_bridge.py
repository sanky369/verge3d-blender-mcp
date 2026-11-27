"""Optional Blender Add-on: Verge3D MCP Live Bridge.

Install this single file in Blender (Edit -> Preferences -> Add-ons -> Install from Disk)
and click "Start Verge3D MCP Bridge" in the 3D Viewport N-panel ("Verge3D MCP" tab) to let
verge3d-mcp control your live open Blender session on 127.0.0.1:9877.

Note: Headless Blender CLI mode in verge3d-mcp works without this add-on.

Security: while running, the bridge executes any Python code sent to 127.0.0.1:<port>
inside Blender, with no authentication. It only listens on the loopback interface, but
any program running on this computer can use it. Stop the bridge when you are not using it.
"""

bl_info = {
    "name": "Verge3D MCP Bridge",
    "author": "Tinkerbrains Studio",
    "version": (0, 1, 0),
    "blender": (4, 0, 0),
    "location": "View3D > Sidebar > Verge3D MCP",
    "description": "Local TCP bridge allowing verge3d-mcp to inspect, configure, and export the active Blender scene.",
    "category": "Import-Export",
}

import json
import queue
import socket
import threading
import traceback

import bpy

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9877

_server_sock = None
_server_thread = None
_running = False
_task_queue: queue.Queue = queue.Queue()


def _handle_client(conn: socket.socket) -> None:
    try:
        chunks = []
        while True:
            data = conn.recv(65536)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if not raw:
            return
        req = json.loads(raw)
        action = req.get("action")

        if action == "ping":
            resp = {
                "ok": True,
                "bridge": "verge3d_mcp_bridge",
                "blender_version": ".".join(str(x) for x in bpy.app.version),
                "filepath": bpy.data.filepath,
                "verge3d_loaded": hasattr(bpy.ops.export_scene, "v3d_gltf"),
            }
            conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
            return

        if action == "execute":
            code = req.get("code", "")
            try:
                timeout = max(1.0, min(float(req.get("timeout", 300.0)), 3600.0))
            except (TypeError, ValueError):
                timeout = 300.0
            done_evt = threading.Event()
            box = {}
            _task_queue.put((code, done_evt, box))
            if not done_evt.wait(timeout=timeout):
                # Too late to cancel safely: mark so the main thread skips it if still queued.
                box["cancelled"] = True
            resp = box.get(
                "resp",
                {"ok": False, "error": f"Execution did not finish in Blender within {timeout:.0f}s."},
            )
            conn.sendall((json.dumps(resp, default=str) + "\n").encode("utf-8"))
            return

        conn.sendall((json.dumps({"ok": False, "error": f"Unknown action: {action}"}) + "\n").encode("utf-8"))
    except Exception as exc:
        try:
            conn.sendall(
                (json.dumps({"ok": False, "error": str(exc), "traceback": traceback.format_exc()}) + "\n").encode("utf-8")
            )
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _accept_loop(sock: socket.socket) -> None:
    global _running
    while _running:
        try:
            conn, _ = sock.accept()
        except OSError:
            break
        threading.Thread(target=_handle_client, args=(conn,), daemon=True).start()


def _main_thread_pump() -> float | None:
    while not _task_queue.empty():
        try:
            code, done_evt, box = _task_queue.get_nowait()
        except queue.Empty:
            break
        if box.get("cancelled"):
            done_evt.set()
            continue
        try:
            ns = {"bpy": bpy, "_res": None}
            exec(compile(code, "<verge3d_mcp>", "exec"), ns, ns)
            box["resp"] = {"ok": True, "result": ns.get("_res")}
        except Exception as exc:
            box["resp"] = {
                "ok": False,
                "error": str(exc),
                "error_type": type(exc).__name__,
                "traceback": traceback.format_exc(),
            }
        finally:
            done_evt.set()
    return 0.05 if _running else None


def start_bridge(port: int = DEFAULT_PORT) -> None:
    global _server_sock, _server_thread, _running
    if _running:
        return
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((DEFAULT_HOST, port))
    sock.listen(8)
    _server_sock = sock
    _running = True
    _server_thread = threading.Thread(target=_accept_loop, args=(sock,), daemon=True)
    _server_thread.start()
    bpy.app.timers.register(_main_thread_pump, first_interval=0.05, persistent=True)


def stop_bridge() -> None:
    global _server_sock, _running
    _running = False
    if _server_sock is not None:
        try:
            _server_sock.close()
        except OSError:
            pass
        _server_sock = None


class V3DMCP_OT_StartBridge(bpy.types.Operator):
    bl_idname = "v3dmcp.start_bridge"
    bl_label = "Start Verge3D MCP Bridge"

    def execute(self, context):
        port = context.scene.v3dmcp_port
        try:
            start_bridge(port)
            self.report({"INFO"}, f"Verge3D MCP Bridge listening on {DEFAULT_HOST}:{port}")
        except OSError as exc:
            self.report({"ERROR"}, f"Failed to start bridge on port {port}: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class V3DMCP_OT_StopBridge(bpy.types.Operator):
    bl_idname = "v3dmcp.stop_bridge"
    bl_label = "Stop Verge3D MCP Bridge"

    def execute(self, context):
        stop_bridge()
        self.report({"INFO"}, "Verge3D MCP Bridge stopped.")
        return {"FINISHED"}


class V3DMCP_PT_Panel(bpy.types.Panel):
    bl_label = "Verge3D MCP"
    bl_idname = "V3DMCP_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Verge3D MCP"

    def draw(self, context):
        layout = self.layout
        layout.prop(context.scene, "v3dmcp_port")
        if _running:
            layout.label(text=f"Status: Listening on :{context.scene.v3dmcp_port}", icon="CHECKMARK")
            layout.operator("v3dmcp.stop_bridge", icon="CANCEL")
        else:
            layout.label(text="Status: Stopped", icon="X")
            layout.operator("v3dmcp.start_bridge", icon="PLAY")


def register() -> None:
    bpy.types.Scene.v3dmcp_port = bpy.props.IntProperty(
        name="Port", default=DEFAULT_PORT, min=1024, max=65535
    )
    bpy.utils.register_class(V3DMCP_OT_StartBridge)
    bpy.utils.register_class(V3DMCP_OT_StopBridge)
    bpy.utils.register_class(V3DMCP_PT_Panel)


def unregister() -> None:
    stop_bridge()
    bpy.utils.unregister_class(V3DMCP_PT_Panel)
    bpy.utils.unregister_class(V3DMCP_OT_StopBridge)
    bpy.utils.unregister_class(V3DMCP_OT_StartBridge)
    del bpy.types.Scene.v3dmcp_port


if __name__ == "__main__":
    register()
