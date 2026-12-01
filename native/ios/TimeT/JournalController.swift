import SafariServices
import UIKit
import WebKit

final class JournalController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, SFSafariViewControllerDelegate {
    private let site: Site
    private var destination: URL
    private let web: WKWebView
    private let recovery = UIStackView()
    private let spinner = UIActivityIndicatorView(style: .medium)
    private var downloads: [ObjectIdentifier: URL] = [:]
    private let canvas = UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 0.043, green: 0.078, blue: 0.125, alpha: 1)
            : UIColor(red: 0.973, green: 0.973, blue: 0.949, alpha: 1)
    }

    init(site: Site, initial: URL) {
        self.site = site
        let configuration = WKWebViewConfiguration()
        configuration.allowsInlineMediaPlayback = true
        configuration.mediaTypesRequiringUserActionForPlayback = .video
        #if DEBUG && targetEnvironment(simulator)
        if site.origin.host == "127.0.0.1" {
            let args = ProcessInfo.processInfo.arguments
            if #available(iOS 17, *), let index = args.firstIndex(of: "--fixture-store"), args.indices.contains(index + 1),
               let identifier = UUID(uuidString: args[index + 1]) {
                configuration.websiteDataStore = WKWebsiteDataStore(forIdentifier: identifier)
            } else if args.contains("--ephemeral-fixture") {
                configuration.websiteDataStore = .nonPersistent()
            }
        }
        #endif
        web = WKWebView(frame: .zero, configuration: configuration)
        destination = initial
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { fatalError("Use init(site:initial:)") }
    override var preferredStatusBarStyle: UIStatusBarStyle { traitCollection.userInterfaceStyle == .dark ? .lightContent : .darkContent }
    private var chinese: Bool { Locale.preferredLanguages.first?.hasPrefix("zh") == true }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = canvas
        web.isOpaque = false
        web.backgroundColor = canvas
        web.scrollView.backgroundColor = canvas
        web.scrollView.contentInsetAdjustmentBehavior = .never
        web.allowsBackForwardNavigationGestures = true
        web.uiDelegate = self
        web.navigationDelegate = self
        web.accessibilityIdentifier = "TimeTWeb"
        web.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(web)
        NSLayoutConstraint.activate([
            web.leadingAnchor.constraint(equalTo: view.leadingAnchor), web.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            web.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor), web.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        let message = UILabel()
        message.text = chinese ? "暂时无法连接 TimeT" : "TimeT is currently unreachable"
        message.textColor = .label
        message.font = .preferredFont(forTextStyle: .headline)
        message.adjustsFontForContentSizeCategory = true
        message.numberOfLines = 0
        message.textAlignment = .center
        let retry = UIButton(type: .system)
        retry.setTitle(chinese ? "重新连接" : "Reconnect", for: .normal)
        retry.accessibilityIdentifier = "retryConnection"
        retry.addTarget(self, action: #selector(loadDestination), for: .touchUpInside)
        recovery.axis = .vertical
        recovery.alignment = .center
        recovery.spacing = 8
        recovery.addArrangedSubview(message)
        recovery.addArrangedSubview(retry)
        for element in [recovery as UIView, spinner as UIView] {
            element.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(element)
            NSLayoutConstraint.activate([
                element.centerXAnchor.constraint(equalTo: view.centerXAnchor), element.centerYAnchor.constraint(equalTo: view.centerYAnchor),
                element.widthAnchor.constraint(lessThanOrEqualTo: view.safeAreaLayoutGuide.widthAnchor, constant: -32),
            ])
        }
        spinner.color = .label
        spinner.hidesWhenStopped = true
        loadDestination()
    }

    func open(_ link: URL) {
        guard let safeURL = site.destination(for: link) else { return }
        destination = safeURL
        if isViewLoaded { loadDestination() }
    }

    @objc private func loadDestination() {
        recovery.isHidden = true
        web.isHidden = false
        spinner.startAnimating()
        web.load(URLRequest(url: destination))
    }

    private func failed(_ error: Error) {
        let ns = error as NSError
        if ns.domain == NSURLErrorDomain && ns.code == NSURLErrorCancelled { return }
        spinner.stopAnimating()
        web.isHidden = true
        recovery.isHidden = false
        UIAccessibility.post(notification: .layoutChanged, argument: recovery.arrangedSubviews.first)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { failed(error) }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { failed(error) }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        spinner.stopAnimating()
        recovery.isHidden = true
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { loadDestination() }

    private func owns(_ origin: WKSecurityOrigin) -> Bool {
        var components = URLComponents()
        components.scheme = origin.protocol
        components.host = origin.host
        if origin.port > 0 { components.port = origin.port }
        return components.url.map(site.matchesOrigin) ?? false
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if action.shouldPerformDownload && action.sourceFrame.isMainFrame && owns(action.sourceFrame.securityOrigin) {
            let embedded = url.scheme == "blob" ? URL(string: String(url.absoluteString.dropFirst("blob:".count))) : nil
            if site.matchesOrigin(url) || embedded.map(site.matchesOrigin) == true { decisionHandler(.download); return }
        }
        if site.matchesOrigin(url) {
            if action.targetFrame == nil {
                decisionHandler(.cancel)
                webView.load(action.request)
            } else {
                if action.targetFrame?.isMainFrame == true { destination = url }
                decisionHandler(.allow)
            }
            return
        }
        decisionHandler(.cancel)
        // External pages get a separate browser, only following an explicit link.
        if action.navigationType == .linkActivated, action.sourceFrame.isMainFrame, owns(action.sourceFrame.securityOrigin),
           url.scheme?.lowercased() == "https", url.host != nil, url.user == nil, url.password == nil {
            let browser = SFSafariViewController(url: url)
            browser.delegate = self
            browser.dismissButtonStyle = .done
            present(browser, animated: true)
        }
    }

    func safariViewControllerDidFinish(_ controller: SFSafariViewController) {
        controller.dismiss(animated: true)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if response.isForMainFrame, let http = response.response as? HTTPURLResponse, http.statusCode >= 400 {
            decisionHandler(.cancel)
            failed(URLError(.badServerResponse))
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        let permitted = type == .microphone && frame.isMainFrame && owns(origin) && owns(frame.securityOrigin)
        decisionHandler(permitted ? .prompt : .deny)
    }

    // Web and iPhone consume the same authenticated Markdown blob. Only this
    // document type is passed to the system share sheet.
    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }
    func download(_ download: WKDownload, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                  decisionHandler: @escaping (WKDownload.RedirectPolicy) -> Void) {
        decisionHandler(request.url.map(site.matchesOrigin) == true ? .allow : .cancel)
    }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let clean = (suggestedFilename as NSString).lastPathComponent
        guard clean.lowercased().hasSuffix(".md"), !clean.hasPrefix("."),
              clean.utf8.count <= 160, !clean.contains(":") else { completionHandler(nil); return }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
            let file = folder.appendingPathComponent(clean)
            downloads[ObjectIdentifier(download)] = file
            completionHandler(file)
        } catch { completionHandler(nil) }
    }
    func downloadDidFinish(_ download: WKDownload) {
        guard let file = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
        let remove = { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
        guard viewIfLoaded?.window != nil, presentedViewController == nil else { _ = remove(); return }
        let share = UIActivityViewController(activityItems: [file], applicationActivities: nil)
        share.popoverPresentationController?.sourceView = view
        share.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.midY, width: 1, height: 1)
        share.completionWithItemsHandler = { _, _, _, _ in _ = remove() }
        present(share, animated: true)
    }
    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let file = downloads.removeValue(forKey: ObjectIdentifier(download)) {
            try? FileManager.default.removeItem(at: file.deletingLastPathComponent())
        }
    }
}
