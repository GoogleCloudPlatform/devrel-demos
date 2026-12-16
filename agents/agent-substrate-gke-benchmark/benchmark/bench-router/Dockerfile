FROM golang:1.27 AS builder
WORKDIR /src
COPY go.mod ./
COPY main.go ./
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o /out/bench-router .

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=builder /out/bench-router /bench-router
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/bench-router"]
