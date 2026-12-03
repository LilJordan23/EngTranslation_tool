import AppKit
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate {
    private let defaultPort = 8000
    private let portSpan = 10
    private var window: NSWindow?
    private var webView: WKWebView?
    private var serverProcess: Process?
    private var logHandle: FileHandle?
    private var isTerminating = false
    private let launchInstanceID = UUID().uuidString

    private var preferredPort: Int {
        guard
            let raw = ProcessInfo.processInfo.environment["SCITRANS_PORT"],
            let value = Int(raw),
            value > 0
        else {
            return defaultPort
        }
        return value
    }

    private var ports: [Int] {
        Array(preferredPort..<(preferredPort + portSpan))
    }

    private var serverURL: URL? {
        let executable = Bundle.main.bundleURL
            .appendingPathComponent("Contents")
            .appendingPathComponent("Resources")
            .appendingPathComponent("SciTransServer.app")
            .appendingPathComponent("Contents")
            .appendingPathComponent("MacOS")
            .appendingPathComponent("SciTrans")
        return FileManager.default.isExecutableFile(atPath: executable.path) ? executable : nil
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        createWindow()

        guard let window else {
            return
        }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        showStatus(
            title: "正在启动 SciTrans",
            detail: "正在准备本地翻译服务，请稍候。"
        )

        launchServer()
        waitForServer(attempt: 0)
    }

    func applicationShouldHandleReopen(
        _ sender: NSApplication,
        hasVisibleWindows flag: Bool
    ) -> Bool {
        if !flag {
            window?.makeKeyAndOrderFront(nil)
        }
        NSApp.activate(ignoringOtherApps: true)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    func applicationWillTerminate(_ notification: Notification) {
        isTerminating = true
        if serverProcess?.isRunning == true {
            serverProcess?.terminate()
        }
        try? logHandle?.close()
    }

    func windowWillClose(_ notification: Notification) {
        NSApp.terminate(nil)
    }

    private func createWindow() {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()

        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.autoresizingMask = [.width, .height]
        webView.uiDelegate = self

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1280, height: 840),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "SciTrans"
        window.minSize = NSSize(width: 960, height: 640)
        window.contentView = webView
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.center()

        self.window = window
        self.webView = webView
    }

    private func buildMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenuItem.submenu = appMenu
        appMenu.addItem(
            withTitle: "关于 SciTrans",
            action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
            keyEquivalent: ""
        )
        appMenu.addItem(.separator())
        appMenu.addItem(
            withTitle: "隐藏 SciTrans",
            action: #selector(NSApplication.hide(_:)),
            keyEquivalent: "h"
        )
        appMenu.addItem(
            withTitle: "隐藏其他应用",
            action: #selector(NSApplication.hideOtherApplications(_:)),
            keyEquivalent: "h"
        ).keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(
            withTitle: "显示全部",
            action: #selector(NSApplication.unhideAllApplications(_:)),
            keyEquivalent: ""
        )
        appMenu.addItem(.separator())
        appMenu.addItem(
            withTitle: "退出 SciTrans",
            action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "编辑")
        editMenuItem.submenu = editMenu
        editMenu.addItem(
            withTitle: "撤销",
            action: Selector(("undo:")),
            keyEquivalent: "z"
        )
        editMenu.addItem(
            withTitle: "重做",
            action: Selector(("redo:")),
            keyEquivalent: "Z"
        )
        editMenu.addItem(.separator())
        editMenu.addItem(
            withTitle: "剪切",
            action: #selector(NSText.cut(_:)),
            keyEquivalent: "x"
        )
        editMenu.addItem(
            withTitle: "复制",
            action: #selector(NSText.copy(_:)),
            keyEquivalent: "c"
        )
        editMenu.addItem(
            withTitle: "粘贴",
            action: #selector(NSText.paste(_:)),
            keyEquivalent: "v"
        )
        editMenu.addItem(
            withTitle: "全选",
            action: #selector(NSText.selectAll(_:)),
            keyEquivalent: "a"
        )

        let viewMenuItem = NSMenuItem()
        mainMenu.addItem(viewMenuItem)
        let viewMenu = NSMenu(title: "显示")
        viewMenuItem.submenu = viewMenu
        viewMenu.addItem(
            withTitle: "重新载入",
            action: #selector(reloadPage),
            keyEquivalent: "r"
        ).target = self
        viewMenu.addItem(
            withTitle: "实际大小",
            action: #selector(resetZoom),
            keyEquivalent: "0"
        ).target = self
        viewMenu.addItem(.separator())
        viewMenu.addItem(
            withTitle: "放大",
            action: #selector(zoomIn),
            keyEquivalent: "+"
        ).target = self
        viewMenu.addItem(
            withTitle: "缩小",
            action: #selector(zoomOut),
            keyEquivalent: "-"
        ).target = self

        let windowMenuItem = NSMenuItem()
        mainMenu.addItem(windowMenuItem)
        let windowMenu = NSMenu(title: "窗口")
        windowMenuItem.submenu = windowMenu
        windowMenu.addItem(
            withTitle: "最小化",
            action: #selector(NSWindow.performMiniaturize(_:)),
            keyEquivalent: "m"
        )
        windowMenu.addItem(
            withTitle: "缩放",
            action: #selector(NSWindow.performZoom(_:)),
            keyEquivalent: ""
        )
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = mainMenu
    }

    @objc private func reloadPage() {
        webView?.reload()
    }

    @objc private func resetZoom() {
        webView?.pageZoom = 1
    }

    @objc private func zoomIn() {
        guard let webView else { return }
        webView.pageZoom = min(webView.pageZoom + 0.1, 2.0)
    }

    @objc private func zoomOut() {
        guard let webView else { return }
        webView.pageZoom = max(webView.pageZoom - 0.1, 0.5)
    }

    private func loadWorkbench(port: Int) {
        guard let webView else { return }
        guard let url = URL(string: "http://127.0.0.1:\(port)/") else { return }
        webView.load(URLRequest(url: url))
    }

    private func showStatus(title: String, detail: String) {
        let html = """
        <!doctype html>
        <html lang="zh-CN">
        <head>
          <meta charset="utf-8">
          <meta name="viewport" content="width=device-width, initial-scale=1">
          <style>
            :root { color-scheme: light dark; }
            body {
              margin: 0;
              min-height: 100vh;
              display: grid;
              place-items: center;
              font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
              background: #f4f5f7;
              color: #20242a;
            }
            main { max-width: 520px; padding: 40px; text-align: center; }
            .mark {
              width: 52px;
              height: 52px;
              margin: 0 auto 22px;
              border-radius: 13px;
              display: grid;
              place-items: center;
              background: #0f766e;
              color: white;
              font-size: 22px;
              font-weight: 700;
            }
            h1 { margin: 0 0 10px; font-size: 24px; letter-spacing: 0; }
            p { margin: 0; color: #626a73; line-height: 1.7; }
            .spinner {
              width: 22px;
              height: 22px;
              margin: 26px auto 0;
              border: 3px solid #d9dde2;
              border-top-color: #0f766e;
              border-radius: 50%;
              animation: spin .8s linear infinite;
            }
            @keyframes spin { to { transform: rotate(360deg); } }
            @media (prefers-color-scheme: dark) {
              body { background: #17191c; color: #f0f2f4; }
              p { color: #aeb5bd; }
              .spinner { border-color: #33383f; border-top-color: #2dd4bf; }
            }
          </style>
        </head>
        <body>
          <main>
            <div class="mark">S</div>
            <h1>\(title)</h1>
            <p>\(detail)</p>
            <div class="spinner"></div>
          </main>
        </body>
        </html>
        """
        webView?.loadHTMLString(html, baseURL: nil)
    }

    private func findLauncherPort() -> Int? {
        ports.first(where: isLauncherServer)
    }

    private func isLauncherServer(port: Int) -> Bool {
        guard let payload = healthPayload(port: port) else {
            return false
        }
        return payload["status"] as? String == "ok"
            && payload["instance_id"] as? String == launchInstanceID
    }

    private func healthPayload(port: Int) -> [String: Any]? {
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/curl")
        process.arguments = [
            "-fsS",
            "--max-time",
            "1.5",
            "http://127.0.0.1:\(port)/api/health",
        ]
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
            process.waitUntilExit()
            guard process.terminationStatus == 0 else {
                return nil
            }
            let data = output.fileHandleForReading.readDataToEndOfFile()
            guard
                let object = try? JSONSerialization.jsonObject(with: data),
                let payload = object as? [String: Any]
            else {
                return nil
            }
            return payload
        } catch {
            return nil
        }
    }

    private func launchServer() {
        guard let serverURL else {
            showFailure("没有找到 SciTrans 的本地服务组件，请重新构建 macOS 应用。")
            return
        }

        do {
            let logURL = try prepareLogFile()
            let handle = try FileHandle(forWritingTo: logURL)
            _ = try handle.seekToEnd()
            logHandle = handle

            var environment = ProcessInfo.processInfo.environment
            environment["SCITRANS_NO_BROWSER"] = "1"
            environment["SCITRANS_HOST"] = "127.0.0.1"
            environment["SCITRANS_PORT"] = String(preferredPort)
            environment["SCITRANS_REUSE_EXISTING"] = "0"
            environment["SCITRANS_INSTANCE_ID"] = launchInstanceID
            environment["PYTHONUNBUFFERED"] = "1"

            let process = Process()
            process.executableURL = serverURL
            process.environment = environment
            process.currentDirectoryURL = serverURL.deletingLastPathComponent()
            process.standardOutput = handle
            process.standardError = handle
            process.terminationHandler = { [weak self] process in
                DispatchQueue.main.async {
                    guard let self, !self.isTerminating else { return }
                    self.showFailure(
                        "本地服务意外退出，退出码 \(process.terminationStatus)。\n"
                            + "详细日志位于 \(logURL.path)"
                    )
                }
            }
            try process.run()
            serverProcess = process
        } catch {
            showFailure("本地服务启动失败：\(error.localizedDescription)")
        }
    }

    private func prepareLogFile() throws -> URL {
        let logs = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library")
            .appendingPathComponent("Logs")
            .appendingPathComponent("SciTrans")
        try FileManager.default.createDirectory(
            at: logs,
            withIntermediateDirectories: true
        )
        let logURL = logs.appendingPathComponent("server.log")
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        }
        return logURL
    }

    private func waitForServer(attempt: Int) {
        if attempt >= 60 {
            showFailure(
                "本地服务启动超时。\n"
                    + "请查看 ~/Library/Logs/SciTrans/server.log 后重新打开应用。"
            )
            return
        }

        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            guard let self else { return }
            DispatchQueue.global(qos: .userInitiated).async {
                if let port = self.findLauncherPort() {
                    DispatchQueue.main.async {
                        self.loadWorkbench(port: port)
                    }
                } else {
                    self.waitForServer(attempt: attempt + 1)
                }
            }
        }
    }

    private func showFailure(_ message: String) {
        showStatus(title: "SciTrans 启动失败", detail: message)
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if navigationAction.targetFrame == nil {
            webView.load(navigationAction.request)
        }
        return nil
    }
}

let application = NSApplication.shared
let delegate = AppDelegate()
application.setActivationPolicy(.regular)
application.delegate = delegate
application.run()
