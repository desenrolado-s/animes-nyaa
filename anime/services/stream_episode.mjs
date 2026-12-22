#!/usr/bin/env node
import { createRequire } from 'node:module'
import { realpathSync, unlinkSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { randomBytes } from 'node:crypto'
import { createConnection } from 'node:net'
import { pathToFileURL } from 'node:url'
import { spawn } from 'node:child_process'

const [cliPath, magnet, indexText, outputPath, mpvPath] = process.argv.slice(2)
const index = Number(indexText)

const downloadDest = (process.env.ANIME_NYAA_DOWNLOAD_DEST || '').trim()
const isDownloadMode = Boolean(downloadDest)

if (!cliPath || !magnet || !Number.isInteger(index) || index < -1 || !outputPath || (!isDownloadMode && !mpvPath)) {
  console.error('Uso: stream_episode.mjs <webtorrent-cli> <magnet> <índice> <pasta> <mpv>')
  process.exit(2)
}

// Em Linux, caminhos de Unix domain sockets têm limite estrito de 108 bytes (sun_path).
// Usar tmpdir() com um token aleatório por sessão garante tamanho curto (<35 bytes),
// unicidade por execução e previne conflitos caso um PID antigo seja reutilizado.
const sessionToken = randomBytes(4).toString('hex')
const envIpcSocket = (process.env.ANIME_NYAA_IPC_SOCKET || '').trim()
const ipcSocketPath = envIpcSocket || join(tmpdir(), `nyaa-mpv-${process.pid}-${sessionToken}.sock`)
try { unlinkSync(ipcSocketPath) } catch {}
try {
  const { writeFileSync } = await import('node:fs')
  writeFileSync(join(outputPath, 'session.pid'), String(process.pid))
} catch {}

const requireFromCli = createRequire(realpathSync(cliPath))
const webtorrentModule = requireFromCli.resolve('webtorrent')
const { default: WebTorrent } = await import(pathToFileURL(webtorrentModule).href)
const client = new WebTorrent({ torrentPort: 0, dhtPort: 0 })
console.log('STATUS: Conectando aos peers do torrent…')
const torrent = client.add(magnet, { path: outputPath, deselect: true })

torrent.on('wire', () => {
  if (!torrent.ready) {
    console.log(`STATUS: Conectado a ${torrent.numPeers} peer(s)…`)
  }
})

const streamServer = client.createServer({}, 'node')
const server = streamServer.server

function waitFor(emitter, successEvent) {
  return new Promise((resolve, reject) => {
    const onError = error => {
      emitter.removeListener(successEvent, onSuccess)
      reject(error)
    }
    const onSuccess = (...args) => {
      emitter.removeListener('error', onError)
      resolve(args)
    }
    emitter.once('error', onError)
    emitter.once(successEvent, onSuccess)
  })
}

let player
let ipcSocket
let pollInterval
let exitCode = 0

async function cleanupStorage() {
  if (outputPath && outputPath.includes('anime-nyaa-')) {
    try {
      const { rmSync } = await import('node:fs')
      rmSync(outputPath, { recursive: true, force: true })
    } catch {}
  }
}

for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.once(signal, async () => {
    if (pollInterval) clearInterval(pollInterval)
    if (ipcSocket && !ipcSocket.destroyed) {
      ipcSocket.destroy()
    }
    if (player && player.exitCode === null && player.signalCode === null) {
      player.kill('SIGTERM')
      await new Promise(resolve => {
        player.once('exit', resolve)
        setTimeout(resolve, 1500)
      })
    }
    try { await new Promise(resolve => client.destroy(() => resolve())) } catch {}
    try { await new Promise(resolve => streamServer.close(resolve)) } catch {}
    try { unlinkSync(ipcSocketPath) } catch {}
    if (isDownloadMode) {
      try { unlinkSync(`${downloadDest}.part`) } catch {}
    }
    await cleanupStorage()
    process.exit(1)
  })
}

try {
  const ready = torrent.ready ? Promise.resolve() : waitFor(torrent, 'ready')
  if (isDownloadMode) {
    await ready
    console.log('STATUS: Metadados carregados. Preparando download…')
    const selectedIndex = index === -1
      ? torrent.files.reduce((best, candidate, i, files) => candidate.length > files[best].length ? i : best, 0)
      : index
    const file = torrent.files[selectedIndex]
    if (!file) throw new Error(`Não existe arquivo no índice ${selectedIndex} deste torrent.`)
    for (const candidate of torrent.files) candidate.deselect()
    file.select(1)

    const { createWriteStream, mkdirSync, renameSync, rmSync: removePartial } = await import('node:fs')
    const { dirname } = await import('node:path')
    mkdirSync(dirname(downloadDest), { recursive: true })
    const partPath = `${downloadDest}.part`
    const totalBytes = Number(file.length || 0)
    let copied = 0
    let lastEmitAt = 0

    console.log(`DOWNLOAD:0.00:0:${totalBytes}`)
    await new Promise((resolve, reject) => {
      const readStream = file.createReadStream()
      const writeStream = createWriteStream(partPath)
      const fail = err => {
        try { readStream.destroy() } catch {}
        try { writeStream.destroy() } catch {}
        try { removePartial(partPath, { force: true }) } catch {}
        reject(err)
      }
      readStream.on('data', chunk => {
        copied += chunk.length
        const now = Date.now()
        if ((now - lastEmitAt) >= 500 || (totalBytes > 0 && copied >= totalBytes)) {
          lastEmitAt = now
          const pct = totalBytes > 0 ? Math.min(100, (copied / totalBytes) * 100) : 0
          console.log(`DOWNLOAD:${pct.toFixed(2)}:${copied}:${totalBytes}`)
          console.log(`STATUS: Baixando episódio… ${Math.round(pct)}%`)
        }
      })
      readStream.on('error', fail)
      writeStream.on('error', fail)
      writeStream.on('finish', resolve)
      readStream.pipe(writeStream)
    })
    renameSync(partPath, downloadDest)
    console.log(`DOWNLOAD_DONE:${downloadDest}`)
    exitCode = 0
  } else {
  const listening = waitFor(server, 'listening')
  server.listen(0)
  await Promise.all([ready, listening])
  console.log('STATUS: Metadados carregados. Preparando episódio…')

  const selectedIndex = index === -1
    ? torrent.files.reduce((best, candidate, i, files) => candidate.length > files[best].length ? i : best, 0)
    : index
  const file = torrent.files[selectedIndex]
  if (!file) throw new Error(`Não existe arquivo no índice ${selectedIndex} deste torrent.`)

  // WebTorrent starts ordinary torrents with every file selected. Start deselected
  // and explicitly select only the episode the user chose.
  for (const candidate of torrent.files) candidate.deselect()
  file.select(1)

  const url = `http://127.0.0.1:${server.address().port}${file.streamURL}`

  if (process.env.ANIME_NYAA_SERVE_ONLY === '1') {
    console.log(`STREAM_URL:${url}`)
    await new Promise(resolve => {
      let done = false
      const finish = () => {
        if (done) return
        done = true
        resolve()
      }
      process.stdin.resume()
      process.stdin.on('end', finish)
      process.stdin.on('close', finish)
      process.on('SIGINT', finish)
      process.on('SIGTERM', finish)
    })
    exitCode = 0
  } else {
  try { unlinkSync(ipcSocketPath) } catch {}
  console.log(`STREAM_URL:${url}`)
  console.log('STATUS: Abrindo o reprodutor mpv…')
  const mpvArgs = [
    '--really-quiet',
    '--loop=no',
    '--ontop',
    `--input-ipc-server=${ipcSocketPath}`,
  ]
  const startSeconds = Number(process.env.ANIME_NYAA_START_SECONDS || '0')
  if (Number.isFinite(startSeconds) && startSeconds > 0) {
    mpvArgs.push(`--start=${startSeconds}`)
  }
  const subtitleSid = Number(process.env.ANIME_NYAA_SUBTITLE_SID || '0')
  if (Number.isInteger(subtitleSid) && subtitleSid > 0) {
    mpvArgs.push(`--sid=${subtitleSid}`)
  }
  const subtitleFile = (process.env.ANIME_NYAA_SUBTITLE_FILE || '').trim()
  if (subtitleFile) {
    mpvArgs.push(`--sub-file=${subtitleFile}`)
  }
  const rawSecondarySid = (process.env.ANIME_NYAA_SECONDARY_SID || '').trim()
  const secondaryPos = (process.env.ANIME_NYAA_SECONDARY_SUB_POS || '100').trim() || '100'
  const secondaryAssOverride = (process.env.ANIME_NYAA_SECONDARY_ASS_OVERRIDE || 'no').trim() || 'no'
  if (rawSecondarySid.toLowerCase() === 'auto') {
    mpvArgs.push('--secondary-sid=auto')
    mpvArgs.push(`--secondary-sub-pos=${secondaryPos}`)
    mpvArgs.push(`--secondary-sub-ass-override=${secondaryAssOverride}`)
  } else {
    const secondarySid = Number(rawSecondarySid || '0')
    if (Number.isInteger(secondarySid) && secondarySid > 0) {
      mpvArgs.push(`--secondary-sid=${secondarySid}`)
      mpvArgs.push(`--secondary-sub-pos=${secondaryPos}`)
      mpvArgs.push(`--secondary-sub-ass-override=${secondaryAssOverride}`)
    } else if (subtitleFile && process.env.ANIME_NYAA_OVERLAY_MODE === '1') {
      mpvArgs.push(`--secondary-sub-pos=${secondaryPos}`)
      mpvArgs.push(`--secondary-sub-ass-override=${secondaryAssOverride}`)
    }
  }
  mpvArgs.push(url)
  player = spawn(mpvPath, mpvArgs, { stdio: 'inherit' })

  let playingEmitted = false
  let attempts = 0
  let ipcBuffer = ''
  let lastPos = 0
  let lastDur = 0
  let lastPct = 0
  let lastProgressEmitAt = 0
  let overlayResolved = !(subtitleFile && process.env.ANIME_NYAA_OVERLAY_MODE === '1')
  let overlayQueried = false

  const emitProgress = (force = false) => {
    if (!playingEmitted) return
    const now = Date.now()
    if (!force && (now - lastProgressEmitAt) < 2000) return
    if (lastPos <= 0 && lastPct <= 0) return
    lastProgressEmitAt = now
    const effectivePct = lastPct > 0
      ? Math.min(100, lastPct)
      : (lastDur > 0 && lastPos <= lastDur + 1 ? Math.min(100, (lastPos / lastDur) * 100) : 0)
    console.log(`PROGRESS:${lastPos.toFixed(2)}:${lastDur.toFixed(2)}:${effectivePct.toFixed(2)}`)
  }

  const queryPlaybackState = () => {
    if (ipcSocket && !ipcSocket.destroyed) {
      try {
        ipcSocket.write(JSON.stringify({ command: ['get_property', 'time-pos'], request_id: 1 }) + '\n')
        ipcSocket.write(JSON.stringify({ command: ['get_property', 'playback-time'], request_id: 2 }) + '\n')
        if (playingEmitted) {
          ipcSocket.write(JSON.stringify({ command: ['get_property', 'duration'], request_id: 5 }) + '\n')
          ipcSocket.write(JSON.stringify({ command: ['get_property', 'percent-pos'], request_id: 6 }) + '\n')
        }
      } catch {}
    }
  }

  const markPlaying = () => {
    if (playingEmitted) return
    playingEmitted = true
    if (pollInterval) clearInterval(pollInterval)
    console.log('STATUS:PLAYING Reproduzindo no mpv')
    pollInterval = setInterval(queryPlaybackState, 2000)
    if (!overlayResolved && !overlayQueried && ipcSocket && !ipcSocket.destroyed) {
      overlayQueried = true
      try {
        ipcSocket.write(JSON.stringify({ command: ['get_property', 'track-list'], request_id: 901 }) + '\n')
      } catch {}
    }
  }

  const connectIpc = () => {
    attempts++
    ipcSocket = createConnection(ipcSocketPath)
    ipcSocket.on('connect', () => {
      try {
        ipcSocket.write(JSON.stringify({ command: ['observe_property', 1, 'time-pos'] }) + '\n')
        ipcSocket.write(JSON.stringify({ command: ['observe_property', 2, 'playback-time'] }) + '\n')
        ipcSocket.write(JSON.stringify({ command: ['observe_property', 5, 'duration'] }) + '\n')
        ipcSocket.write(JSON.stringify({ command: ['observe_property', 6, 'percent-pos'] }) + '\n')
        ipcSocket.write(JSON.stringify({ command: ['observe_property', 7, 'eof-reached'] }) + '\n')
        queryPlaybackState()
      } catch {}

      if (pollInterval) clearInterval(pollInterval)
      pollInterval = setInterval(queryPlaybackState, 200)

      ipcSocket.on('data', chunk => {
        ipcBuffer += chunk.toString('utf-8')
        let newlineIndex
        while ((newlineIndex = ipcBuffer.indexOf('\n')) !== -1) {
          const line = ipcBuffer.slice(0, newlineIndex).trim()
          ipcBuffer = ipcBuffer.slice(newlineIndex + 1)
          if (!line) continue

          let isMatch = false
          try {
            const msg = JSON.parse(line)
            if (!overlayResolved && msg.request_id === 901 && msg.error === 'success' && Array.isArray(msg.data)) {
              overlayResolved = true
              const subs = msg.data.filter(t => t && t.type === 'sub' && t.id != null)
              const extTrack = subs.find(t => t.external)
              const embedded = subs.filter(t => !t.external)
              if (extTrack && embedded.length > 0 && !embedded.some(t => t.selected && (t['main-selection'] || 0) === 0)) {
                const bestEmb =
                  embedded.find(t => t.default) ||
                  embedded.find(t => ['por', 'pt', 'pt-br', 'pob', 'pb'].includes(String(t.lang || '').toLowerCase())) ||
                  embedded.find(t => ['eng', 'en'].includes(String(t.lang || '').toLowerCase())) ||
                  embedded.find(t => !t.image) ||
                  embedded[0]
                try {
                  ipcSocket.write(JSON.stringify({ command: ['set_property', 'sid', bestEmb.id] }) + '\n')
                  ipcSocket.write(JSON.stringify({ command: ['set_property', 'secondary-sid', extTrack.id] }) + '\n')
                  ipcSocket.write(JSON.stringify({ command: ['set_property', 'secondary-sub-pos', Number(secondaryPos) || 100] }) + '\n')
                  ipcSocket.write(JSON.stringify({ command: ['set_property', 'secondary-sub-ass-override', secondaryAssOverride] }) + '\n')
                } catch {}
              }
            }
            if (msg.event === 'playback-restart' || msg.event === 'file-loaded') {
              isMatch = true
            } else if (msg.event === 'property-change') {
              if ((msg.name === 'time-pos' || msg.name === 'playback-time') && typeof msg.data === 'number') {
                isMatch = true
                lastPos = Math.max(0, msg.data)
                emitProgress(false)
              } else if (msg.name === 'duration' && typeof msg.data === 'number') {
                lastDur = Math.max(0, msg.data)
              } else if (msg.name === 'percent-pos' && typeof msg.data === 'number') {
                lastPct = Math.max(0, Math.min(100, msg.data))
              } else if (msg.name === 'eof-reached' && msg.data === true) {
                emitProgress(true)
                console.log('STATUS:EOF')
              }
            } else if (msg.error === 'success' && typeof msg.data === 'number') {
              if (!msg.request_id || msg.request_id === 1 || msg.request_id === 2) {
                isMatch = true
                lastPos = Math.max(0, msg.data)
                emitProgress(false)
              } else if (msg.request_id === 5) {
                lastDur = Math.max(0, msg.data)
              } else if (msg.request_id === 6) {
                lastPct = Math.max(0, Math.min(100, msg.data))
              }
            } else if (msg.error === 'success' && msg.request_id === 7 && msg.data === true) {
              emitProgress(true)
              console.log('STATUS:EOF')
            }
          } catch {}

          if (!isMatch && (line.includes('"playback-restart"') || line.includes('"file-loaded"'))) {
            isMatch = true
          }

          if (isMatch && !playingEmitted) {
            markPlaying()
          }
        }
      })
    })
    ipcSocket.on('error', () => {
      if (pollInterval) clearInterval(pollInterval)
      ipcSocket.destroy()
      if (!playingEmitted && attempts < 100 && player && player.exitCode === null) {
        setTimeout(connectIpc, 50)
      }
    })
  }
  setTimeout(connectIpc, 50)

  exitCode = await new Promise((resolve, reject) => {
    player.once('error', reject)
    player.once('exit', (code, signal) => {
      emitProgress(true)
      resolve(code ?? (signal ? 1 : 0))
    })
  })
  }
  }
} catch (error) {
  console.error(error?.stack || String(error))
  exitCode = 1
} finally {
  if (pollInterval) clearInterval(pollInterval)
  if (ipcSocket && !ipcSocket.destroyed) {
    ipcSocket.destroy()
  }
  if (player && player.exitCode === null && player.signalCode === null) {
    player.kill('SIGTERM')
    await new Promise(resolve => {
      player.once('exit', resolve)
      setTimeout(resolve, 1500)
    })
  }
  try { await new Promise(resolve => client.destroy(() => resolve())) } catch {}
  try { await new Promise(resolve => streamServer.close(resolve)) } catch {}
  try { unlinkSync(ipcSocketPath) } catch {}
  await cleanupStorage()
}

process.exitCode = exitCode
