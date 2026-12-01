import Foundation

struct Site {
    static let published = URL(string: "https://time.trackinbal.win")!
    static let routes = Set(["", "login", "register", "conversation", "knowledge", "dashboard", "tracker",
                             "goals", "reviews", "reports", "overview", "visions", "deliverables"])
    let origin: URL

    init(arguments: [String] = ProcessInfo.processInfo.arguments) {
        #if DEBUG && targetEnvironment(simulator)
        if let index = arguments.firstIndex(of: "--fixture-origin"), arguments.indices.contains(index + 1),
           let parts = URLComponents(string: arguments[index + 1]),
           ["http", "https"].contains(parts.scheme?.lowercased()), parts.host == "127.0.0.1",
           let port = parts.port, (1...65535).contains(port), parts.user == nil, parts.password == nil,
           ["", "/"].contains(parts.path), parts.query == nil, parts.fragment == nil, let url = parts.url {
            origin = url
            return
        }
        #endif
        origin = Self.published
    }

    var home: URL { origin.appendingPathComponent("conversation") }

    func matchesOrigin(_ url: URL) -> Bool {
        guard let target = URLComponents(url: url, resolvingAgainstBaseURL: false),
              target.user == nil, target.password == nil,
              let scheme = target.scheme?.lowercased(), scheme == origin.scheme,
              target.host?.lowercased() == origin.host else { return false }
        let standard = scheme == "https" ? 443 : 80
        return (target.port ?? standard) == (origin.port ?? standard)
    }

    // timet://knowledge?node=… or an associated, same-site HTTPS URL.
    func destination(for link: URL) -> URL? {
        guard let input = URLComponents(url: link, resolvingAgainstBaseURL: false),
              input.user == nil, input.password == nil else { return nil }
        let path: String
        if input.scheme?.lowercased() == "timet" {
            guard input.port == nil, let route = input.host?.lowercased(), !route.isEmpty,
                  ["", "/"].contains(input.percentEncodedPath), Self.routes.contains(route) else { return nil }
            path = "/" + route
        } else {
            guard matchesOrigin(link) else { return nil }
            let clean = input.percentEncodedPath
            let name = clean.hasSuffix("/") ? String(clean.dropLast()) : clean
            guard name.isEmpty || (name.hasPrefix("/") && Self.routes.contains(String(name.dropFirst()))) else { return nil }
            path = name.isEmpty ? "/conversation" : name
        }
        var parts = URLComponents(url: origin, resolvingAgainstBaseURL: false)
        parts?.percentEncodedPath = path
        parts?.percentEncodedQuery = input.percentEncodedQuery
        parts?.percentEncodedFragment = input.percentEncodedFragment
        return parts?.url
    }
}
