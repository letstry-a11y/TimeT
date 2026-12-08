import UIKit
import XCTest

final class JournalUITests: XCTestCase {
    let origin = URL(string: "http://127.0.0.1:18086")!

    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    // The side gutter is always the web page background in portrait.
    private func gutterBrightness(_ image: UIImage) -> Double? {
        guard let screen = image.cgImage,
              let sample = screen.cropping(to: CGRect(x: 6, y: screen.height / 2, width: 3, height: 3)) else { return nil }
        var pixels = [UInt8](repeating: 0, count: 4)
        guard let context = CGContext(data: &pixels, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        context.draw(sample, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        return Double(Int(pixels[0]) + Int(pixels[1]) + Int(pixels[2])) / (255 * 3)
    }

    private struct Account {
        let name: String
        let email: String
        let password: String
        let token: String
    }

    private func makeAccount() async throws -> Account {
        // Only this explicitly identified, temporary API may receive test records.
        let (health, _) = try await URLSession.shared.data(from: origin.appendingPathComponent("health"))
        let identity = try JSONSerialization.jsonObject(with: health) as? [String: Any]
        guard identity?["app"] as? String == "TimeTracker isolated acceptance" else {
            throw XCTSkip("Start the isolated acceptance service on port 18086.")
        }
        let name = "ios" + UUID().uuidString.prefix(10).lowercased().replacingOccurrences(of: "-", with: "")
        let email = name + "@example.com"
        let password = "TestOnly" + UUID().uuidString.prefix(8)
        var request = URLRequest(url: origin.appendingPathComponent("api/v1/auth/register"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["email": email, "username": name, "password": password])
        let (_, registered) = try await URLSession.shared.data(for: request)
        XCTAssertEqual((registered as? HTTPURLResponse)?.statusCode, 201)
        request = URLRequest(url: origin.appendingPathComponent("api/v1/auth/login"))
        request.httpMethod = "POST"
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        var form = URLComponents()
        form.queryItems = [URLQueryItem(name: "username", value: email), URLQueryItem(name: "password", value: password)]
        request.httpBody = form.percentEncodedQuery?.data(using: .utf8)
        let (tokens, _) = try await URLSession.shared.data(for: request)
        let fields = try JSONSerialization.jsonObject(with: tokens) as? [String: Any]
        let token = try XCTUnwrap(fields?["access_token"] as? String)
        return Account(name: name, email: email, password: password, token: token)
    }

    @available(iOS 16.4, *)
    @MainActor private func login(_ account: Account, link: URL) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["--fixture-origin", "https://127.0.0.1:18486", "--fixture-store", UUID().uuidString]
        app.launch()
        app.open(link)
        let emailField = app.webViews.textFields.firstMatch
        XCTAssertTrue(emailField.waitForExistence(timeout: 25))
        emailField.tap()
        emailField.typeText(account.email)
        let passwordField = app.webViews.secureTextFields.firstMatch
        passwordField.tap()
        passwordField.typeText(account.password)
        app.webViews.buttons["登录"].tap()
        return app
    }

    @available(iOS 17, *)
    @MainActor func testComposerStaysAboveSoftwareKeyboard() async throws {
        let account = try await makeAccount()
        let app = login(account, link: URL(string: "timet://conversation")!)
        let editor = app.webViews.textViews.firstMatch
        let send = app.webViews.buttons["发送消息"]
        XCTAssertTrue(editor.waitForExistence(timeout: 25))
        let restingEdge = editor.frame.maxY
        editor.tap()
        let keyboard = app.keyboards.firstMatch
        XCTAssertTrue(keyboard.waitForExistence(timeout: 8))
        editor.typeText("keyboard test\nsecond line")
        let visible = NSPredicate { _, _ in
            let top = keyboard.frame.minY
            return keyboard.exists && editor.isHittable && send.isHittable
                && editor.frame.maxY <= top && send.frame.maxY <= top && editor.frame.minY > 0
        }
        await fulfillment(of: [XCTNSPredicateExpectation(predicate: visible, object: nil)], timeout: 8)
        let proof = XCTAttachment(screenshot: app.screenshot())
        proof.name = "Focused chat composer above software keyboard"
        proof.lifetime = .keepAlways
        add(proof)
        let done = app.buttons.matching(NSPredicate(format: "label IN %@", ["Done", "完成"])).firstMatch
        XCTAssertTrue(done.isHittable)
        done.tap()
        let restored = NSPredicate { _, _ in !keyboard.exists && abs(editor.frame.maxY - restingEdge) < 5 }
        await fulfillment(of: [XCTNSPredicateExpectation(predicate: restored, object: nil)], timeout: 8)
        XCTAssertTrue((editor.value as? String)?.contains("second line") == true)
        editor.tap()
        await fulfillment(of: [XCTNSPredicateExpectation(predicate: visible, object: nil)], timeout: 8)
        send.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        let sent = app.webViews.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "second line")).firstMatch
        XCTAssertTrue(sent.waitForExistence(timeout: 12))
    }

    @available(iOS 17, *)
    @MainActor func testIsolatedLoginDeepLinkAndBook() async throws {
        let account = try await makeAccount()
        let name = account.name, token = account.token
        func save(_ path: String, _ fields: [String: Any], method: String = "PUT") async throws {
            var write = URLRequest(url: origin.appendingPathComponent("api/v1/" + path))
            write.httpMethod = method
            write.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
            write.setValue("application/json", forHTTPHeaderField: "Content-Type")
            write.httpBody = try JSONSerialization.data(withJSONObject: fields)
            let (_, saved) = try await URLSession.shared.data(for: write)
            XCTAssertTrue((200..<300).contains((saved as? HTTPURLResponse)?.statusCode ?? 0), path)
        }
        let book = UUID().uuidString.lowercased(), activity = UUID().uuidString.lowercased()
        let topic = UUID().uuidString.lowercased(), practice = UUID().uuidString.lowercased()
        let insight = UUID().uuidString.lowercased()
        let title = "刻意练习", lesson = "把反馈写成下次能验证的问题"
        let originalNote = "Read about deliberate practice and feedback"
        try await save("journal/activities/" + activity, [
            "category": "daily", "start_time": "2026-12-01T00:00:00Z",
            "end_time": "2026-12-01T00:45:00Z", "note": originalNote,
        ])
        try await save("knowledge/nodes/" + practice, ["kind": "topic", "title": "技术与实践"])
        try await save("knowledge/nodes/" + UUID().uuidString, ["kind": "book", "title": "程序员修炼之道",
                       "author": "David Thomas、Andrew Hunt", "book_status": "to_read", "parent_id": practice])
        try await save("knowledge/nodes/" + topic, ["kind": "topic", "title": "阅读与学习"])
        try await save("knowledge/nodes/" + book, ["kind": "book", "title": title, "book_status": "reading", "parent_id": topic,
                       "author": "安德斯·艾利克森、罗伯特·普尔", "source_type": "activity", "source_id": activity])
        try await save("knowledge/nodes/" + insight, ["kind": "insight", "title": lesson, "parent_id": book,
                       "body": "读完一节，先用自己的话写下理解，再回书里核对。下次读书时，我想检验这一步是否更容易暴露理解上的空白。",
                       "source_type": "activity", "source_id": activity])

        let app = login(account, link: URL(string: "timet://knowledge?node=" + book)!)
        XCTAssertTrue(app.webViews.staticTexts[title].waitForExistence(timeout: 25))
        let note = app.webViews.links.containing(NSPredicate(format: "label CONTAINS %@", "在对话中记心得")).firstMatch
        XCTAssertTrue(note.exists)
        func setAppearance(_ mode: String) async throws {
            // Ask the test host to switch this disposable simulator's actual system appearance.
            var appearance = URLRequest(url: URL(string: "https://127.0.0.1:18486/fixture-appearance/" + mode)!)
            appearance.httpMethod = "POST"
            appearance.setValue("1", forHTTPHeaderField: "X-TimeT-Native-Test")
            let (_, changed) = try await URLSession.shared.data(for: appearance)
            XCTAssertEqual((changed as? HTTPURLResponse)?.statusCode, 204)
        }
        for mode in ["light", "dark"] {
            try await setAppearance(mode)
            var matched = false
            var lastBrightness: Double?
            for _ in 0..<25 {
                let picture = app.screenshot()
                lastBrightness = gutterBrightness(picture.image)
                if let light = lastBrightness, (mode == "light" ? light > 0.65 : light < 0.35) {
                    let shot = XCTAttachment(screenshot: picture)
                    shot.name = mode == "light" ? "Knowledge detail light" : "Knowledge detail dark"
                    shot.lifetime = .keepAlways; add(shot)
                    matched = true; break
                }
                try await Task.sleep(nanoseconds: 200_000_000)
            }
            if !matched {
                let shot = XCTAttachment(screenshot: app.screenshot()); shot.name = "Unmatched system appearance"; shot.lifetime = .keepAlways; add(shot)
            }
            XCTAssertTrue(matched, "Expected appearance " + mode + ", measured gutter " + String(describing: lastBrightness))
        }

        try await setAppearance("light")
        app.open(URL(string: "timet://knowledge")!)
        for name in ["阅读与学习", title, "技术与实践"] {
            let expand = app.webViews.buttons["展开 " + name]
            let collapse = app.webViews.buttons["收起 " + name]
            if !collapse.exists {
                XCTAssertTrue(expand.waitForExistence(timeout: 10)); expand.tap()
            }
        }
        XCTAssertTrue(app.webViews.links.containing(NSPredicate(format: "label CONTAINS %@", lesson)).firstMatch.waitForExistence(timeout: 10))
        let overview = XCTAttachment(screenshot: app.screenshot()); overview.name = "Example knowledge tree"; overview.lifetime = .keepAlways; add(overview)
        try await setAppearance("dark")
        app.open(URL(string: "timet://knowledge?node=" + insight)!)
        let evidence = app.webViews.links.containing(NSPredicate(format: "label CONTAINS %@", originalNote)).firstMatch
        XCTAssertTrue(evidence.waitForExistence(timeout: 15))
        if !evidence.isHittable { app.webViews.firstMatch.swipeUp() }
        let originShot = XCTAttachment(screenshot: app.screenshot()); originShot.name = "Example insight and source"; originShot.lifetime = .keepAlways; add(originShot)
        app.open(URL(string: "timet://knowledge?node=" + book)!)
        XCTAssertTrue(note.waitForExistence(timeout: 15))
        let updated = "Practice note from another client " + name
        try await save("knowledge/nodes/" + book, ["expected_version": 1, "body": updated])
        XCTAssertTrue(app.webViews.staticTexts[updated].waitForExistence(timeout: 35), "The reading view should refresh after another client edits the book.")

        let source = app.webViews.links.containing(NSPredicate(format: "label CONTAINS %@", originalNote)).firstMatch
        source.tap()
        XCTAssertTrue(app.webViews.staticTexts[originalNote].waitForExistence(timeout: 15))
        app.open(URL(string: "timet://knowledge?source_type=activity&source_id=" + activity)!)
        let linkedBook = app.webViews.links.containing(NSPredicate(format: "label CONTAINS %@", title)).firstMatch
        XCTAssertTrue(linkedBook.waitForExistence(timeout: 15)); linkedBook.tap()
        let export = app.webViews.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "导出 Markdown")).firstMatch
        XCTAssertTrue(export.waitForExistence(timeout: 12)); export.tap()
        let downloadButton = app.webViews.buttons["导出当前条目"]
        XCTAssertTrue(downloadButton.waitForExistence(timeout: 8)); downloadButton.tap()
        let sharing = shareSheet(app)
        if !sharing {
            let picture = XCTAttachment(screenshot: app.screenshot())
            picture.name = "Authenticated export state"; picture.lifetime = .keepAlways; add(picture)
        }
        XCTAssertTrue(sharing, "An authenticated Markdown export should open the iOS share sheet.")
        app.open(URL(string: "timet://knowledge?node=" + book)!)
        XCTAssertTrue(note.waitForExistence(timeout: 15))
        note.tap()
        XCTAssertTrue(app.webViews.textViews.firstMatch.waitForExistence(timeout: 15))
        XCTAssertTrue(app.webViews.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", title)).firstMatch.waitForExistence(timeout: 10))

        let voice = app.webViews.buttons["语音输入"]
        try checkDeniedMicrophone(in: app, button: voice)
        XCTAssertTrue(app.webViews.staticTexts.matching(NSPredicate(format: "label CONTAINS %@ OR label CONTAINS %@ OR label CONTAINS %@", "允许麦克风", "麦克风权限", "暂时无法录音")).firstMatch.waitForExistence(timeout: 12))
        let draft = "Draft stays here"
        let editor = app.webViews.textViews.firstMatch
        editor.tap(); editor.typeText(draft)
        let externalText = "记一条经验：先做回读 " + name
        try await save("conversation/messages", ["client_message_id": UUID().uuidString, "text": externalText], method: "POST")
        XCTAssertTrue(app.webViews.staticTexts[externalText].waitForExistence(timeout: 35))
        XCTAssertEqual(editor.value as? String, draft)

        // A malformed custom link may not replace the current page.
        app.open(URL(string: "timet://unknown-host?next=https://example.invalid")!)
        XCTAssertTrue(app.webViews.textViews.firstMatch.exists)
        app.open(URL(string: "timet://knowledge?view=books")!)
        XCTAssertTrue(app.webViews.links.containing(NSPredicate(format: "label CONTAINS %@", title)).firstMatch.waitForExistence(timeout: 15))
    }

    @available(iOS 17, *)
    @MainActor func testWebKitSyntheticDictationCreatesEditableDraft() async throws {
        struct AudioFixture: Decodable { let duration: Double; let transcriptions: Int }
        let statusURL = URL(string: "https://127.0.0.1:18486/fixture-audio/status")!
        func status() async throws -> AudioFixture {
            let (data, _) = try await URLSession.shared.data(from: statusURL)
            return try JSONDecoder().decode(AudioFixture.self, from: data)
        }
        let before = try await status()
        guard before.duration > 0 else { throw XCTSkip("Set TIMET_TEST_AUDIO with a synthetic Mandarin WAV and start the isolated private ASR.") }
        let account = try await makeAccount()
        let app = login(account, link: URL(string: "timet://conversation")!)
        guard app.webViews.textViews.firstMatch.waitForExistence(timeout: 25) else { return XCTFail("Could not open the protected chat.") }
        func newestMessage() async throws -> Int? {
            var path = URLComponents(url: origin.appendingPathComponent("api/v1/conversation/messages"), resolvingAgainstBaseURL: false)!
            path.queryItems = [URLQueryItem(name: "limit", value: "1")]
            var read = URLRequest(url: path.url!)
            read.setValue("Bearer " + account.token, forHTTPHeaderField: "Authorization")
            let (data, response) = try await URLSession.shared.data(for: read)
            XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 200)
            struct History: Decodable {
                struct Message: Decodable { let id: Int }
                let items: [Message]
            }
            return try JSONDecoder().decode(History.self, from: data).items.first?.id
        }
        let message = try await newestMessage()
        app.open(URL(string: "timet://conversation?fixture-audio=1")!)
        let armed = app.webViews.staticTexts["Synthetic audio input"]
        guard armed.waitForExistence(timeout: 15) else { return XCTFail("Synthetic input was not installed. Microphone was not requested.") }
        let record = app.webViews.buttons["语音输入"]
        XCTAssertTrue(record.waitForExistence(timeout: 15)); record.tap()
        let stop = app.webViews.buttons["停止并转写"]
        guard stop.waitForExistence(timeout: 15) else {
            let shot = XCTAttachment(screenshot: app.screenshot()); shot.name = "Audio capture stage"; shot.lifetime = .keepAlways; add(shot)
            return XCTFail("The worklet did not start.")
        }
        try await Task.sleep(nanoseconds: UInt64((before.duration + 2) * 1_000_000_000))
        stop.tap()
        let editor = app.webViews.textViews.firstMatch
        let hasMandarin = NSPredicate { _, _ in
            (editor.value as? String)?.unicodeScalars.contains(where: { (0x3400...0x9fff).contains($0.value) }) == true &&
            app.webViews.buttons["发送消息"].isEnabled
        }
        let ready = XCTNSPredicateExpectation(predicate: hasMandarin, object: nil)
        await fulfillment(of: [ready], timeout: 85)
        let original = try XCTUnwrap(editor.value as? String)
        let after = try await status()
        XCTAssertEqual(after.transcriptions, before.transcriptions + 1)
        let proof = XCTAttachment(screenshot: app.screenshot()); proof.name = "Synthetic speech draft"; proof.lifetime = .keepAlways; add(proof)
        editor.tap(); editor.typeText(" QA")
        XCTAssertTrue((editor.value as? String)?.contains(original) == true)
        XCTAssertTrue((editor.value as? String)?.contains("QA") == true)
        let newest = try await newestMessage()
        XCTAssertEqual(message, newest, "Dictation and editing must not send the draft.")
    }

    @MainActor private func shareSheet(_ app: XCUIApplication) -> Bool {
        let share = app.otherElements["ActivityListView"]
        let save = app.buttons.matching(NSPredicate(format: "label CONTAINS[c] %@ OR label CONTAINS %@", "Save to Files", "存储到")).firstMatch
        return share.waitForExistence(timeout: 5) || save.waitForExistence(timeout: 8)
    }

    @MainActor private func checkDeniedMicrophone(in app: XCUIApplication, button: XCUIElement) throws {
        // Decline access on this test device. The Web UI must keep working without recording.
        let decline: (XCUIElement) -> Bool = { alert in
            let deny = alert.buttons.matching(NSPredicate(format: "label MATCHES[c] %@", ".*(Don.t Allow|Deny|不允许).*")).firstMatch
            if deny.exists { deny.tap(); return true }
            return false
        }
        let monitor = addUIInterruptionMonitor(withDescription: "Microphone permission") { decline($0) }
        defer { removeUIInterruptionMonitor(monitor) }
        button.tap()
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        for surface in [app, springboard] {
            let alert = surface.alerts.firstMatch
            if alert.waitForExistence(timeout: 3) { _ = decline(alert) }
        }
    }

    @available(iOS 16.4, *)
    @MainActor func testMicrophonePermissionExternalBrowserAndMarkdownShare() throws {
        let app = XCUIApplication()
        app.launchArguments = ["--fixture-origin", "https://127.0.0.1:18486", "--ephemeral-fixture"]
        app.launch()
        app.open(URL(string: "timet://conversation?platform-check=1")!)
        let mic = app.webViews.buttons["Check microphone"]
        XCTAssertTrue(mic.waitForExistence(timeout: 15))
        try checkDeniedMicrophone(in: app, button: mic)
        let result = app.webViews.staticTexts.containing(NSPredicate(format: "label BEGINSWITH %@", "Microphone result:")).firstMatch
        XCTAssertTrue(result.waitForExistence(timeout: 10))
        let download = app.webViews.links["Download sample"]
        download.tap()
        XCTAssertTrue(shareSheet(app))
        let attachment = XCTAttachment(screenshot: app.screenshot()); attachment.name = "Markdown share sheet"; attachment.lifetime = .keepAlways; add(attachment)
        // Opening a new deep link clears the system sheet and returns to the trusted page.
        app.open(URL(string: "timet://conversation?platform-check=1")!)
        let external = app.webViews.links["External test page"]
        XCTAssertTrue(external.waitForExistence(timeout: 15))
        external.tap()
        XCTAssertTrue(app.buttons["OpenInSafariButton"].waitForExistence(timeout: 12))
        XCTAssertTrue(app.webViews.staticTexts["External destination loaded"].waitForExistence(timeout: 15))
        let close = app.buttons.matching(NSPredicate(format: "label IN %@", ["Done", "完成"])).firstMatch
        XCTAssertTrue(close.waitForExistence(timeout: 12))
        close.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        XCTAssertTrue(mic.waitForExistence(timeout: 10))
    }

    @MainActor func testUnavailableServerOffersRetry() {
        let app = XCUIApplication()
        app.launchArguments = ["--fixture-origin", "http://127.0.0.1:18488", "--ephemeral-fixture"]
        app.launch()
        let retry = app.buttons["retryConnection"]
        XCTAssertTrue(retry.waitForExistence(timeout: 20))
        retry.tap()
        XCTAssertTrue(retry.waitForExistence(timeout: 20))
    }
}
