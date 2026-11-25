from http.server import HTTPServer, SimpleHTTPRequestHandler


def main() -> None:
    server = HTTPServer(("127.0.0.1", 8080), SimpleHTTPRequestHandler)
    print("http://127.0.0.1:8080")
    server.serve_forever()


if __name__ == "__main__":
    main()
