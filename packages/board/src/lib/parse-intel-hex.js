const decoder = new TextDecoder();

export function parseIntelHex(data) {
  const bytes = [];
  const hex = typeof data === 'string' ? data : decoder.decode(data);
  let extraAddr = 0;
  let sawEof = false;

  const lines = hex.replace(/^\uFEFF/, '').split(/\r?\n/);
  for (let raw of lines) {
    const line = raw.trim();
    if (line.length === 0) continue;
    if (line[0] !== ':') throw new Error("Line not starting with ':': " + line);
    if (line.length < 11) throw new Error('Line too short: ' + line);

    const reclen = parseInt(line.substring(1, 3), 16);
    const recType = parseInt(line.substring(7, 9), 16);
    const addr16 = parseInt(line.substring(3, 7), 16);

    if (line.length !== reclen * 2 + 11) throw new Error('Length mismatch: ' + line);

    let sum = 0;
    for (let i = 0; i < reclen + 5; i++) sum += parseInt(line.substring(i * 2 + 1, i * 2 + 3), 16);
    if ((sum & 0xff) !== 0) throw new Error('Checksum error: ' + line);

    const addr = addr16 + extraAddr;

    switch (recType) {
      case 0: // Data record
        while (bytes.length < addr + reclen) bytes.push(0);
        for (let i = 0; i < reclen; i++) bytes[addr + i] = parseInt(line.substring(i * 2 + 9, i * 2 + 11), 16);
        break;
      case 1: // End Of File record
        sawEof = true;
        break;
      case 2: // Extended Segment Address Record
        extraAddr = parseInt(line.substring(9, 13), 16) * 16;
        break;
      case 4:
        extraAddr = parseInt(line.substring(9, 13), 16) * 0x10000;
        break;
      case 3:
      case 5:
        break; // start address，忽略
      default:
        throw new Error('Unknown record type ' + recType + ': ' + line);
    }
  }
  // 可选：if (!sawEof) throw new Error('Missing EOF record');
  return bytes;
}
