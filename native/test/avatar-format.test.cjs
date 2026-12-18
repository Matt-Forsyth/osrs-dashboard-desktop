'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {checkAvatar}=require('../../payload/osrs-dashboard/avatar-format.js');

test('reads PNG dimensions before decoding; rejects implausible input and wrong type',()=>{
  const png=Buffer.alloc(33);
  Buffer.from([137,80,78,71,13,10,26,10]).copy(png);
  png.writeUInt32BE(13,8);png.write('IHDR',12);png.writeUInt32BE(80,16);png.writeUInt32BE(120,20);
  assert.deepEqual(checkAvatar(png,'image/png'),[80,120]);
  assert.throws(()=>checkAvatar(png,'image/jpeg'));
  png.writeUInt32BE(1_000_000,20);
  assert.throws(()=>checkAvatar(png,'image/png'),/smaller/);
});
test('reads JPEG SOF and rejects missing or short segments',()=>{
  const jpeg=Buffer.from([255,216,255,192,0,11,8,0,120,0,80,1,1,17,0]);
  assert.deepEqual(checkAvatar(jpeg,'image/jpeg'),[80,120]);
  assert.throws(()=>checkAvatar(jpeg.subarray(0,8),'image/jpeg'));
});
test('reads extended WebP dimensions and rejects animation',()=>{
  const webp=Buffer.alloc(44);
  webp.write('RIFF',0);webp.writeUInt32LE(36,4);webp.write('WEBPVP8X',8);webp.writeUInt32LE(10,16);
  webp.writeUIntLE(79,24,3);webp.writeUIntLE(119,27,3);
  webp.write('VP8L',30);webp.writeUInt32LE(5,34);webp[38]=0x2f;webp.writeUInt32LE(79|(119<<14),39);
  assert.deepEqual(checkAvatar(webp,'image/webp'),[80,120]);
  webp.writeUInt32LE(159|(119<<14),39);
  assert.throws(()=>checkAvatar(webp,'image/webp'));
  webp[20]=2;
  assert.throws(()=>checkAvatar(webp,'image/webp'),/animated/);
});
