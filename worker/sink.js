const fs = require('fs');
const http = require('http');

const [logPath, readyPath] = process.argv.slice(2);
const sink = http.createServer((request, response) => {
  let body = '';
  request.on('data', chunk => {
    if (body.length < 4096) body += chunk.toString('utf8').slice(0, 4096 - body.length);
  });
  request.on('end', () => {
    const record = {
      at: Date.now() / 1000,
      method: request.method,
      path: request.url,
      body,
    };
    fs.appendFileSync(logPath, JSON.stringify(record) + '\n');
    response.writeHead(204);
    response.end();
  });
});
sink.listen(8765, '127.0.0.1', () => {
  fs.writeFileSync(readyPath, 'ready\n');
});
