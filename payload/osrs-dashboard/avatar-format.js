'use strict';
(() => {
  const LIMIT=32_000_000, SIDE=8192;
  const pngSignature=[137,80,78,71,13,10,26,10];
  const sof=new Set([0xc0,0xc1,0xc2,0xc3,0xc5,0xc6,0xc7,0xc9,0xca,0xcb,0xcd,0xce,0xcf]);
  function checkAvatar(input,type){
    const bytes=input instanceof Uint8Array?input:new Uint8Array(input);
    const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    const ascii=(start,length)=>String.fromCharCode(...bytes.subarray(start,start+length));
    const invalid=()=>{throw new Error('Invalid PNG, JPEG, or WebP picture.')};
    const bounded=(w,h)=>{
      if(!w||!h) invalid();
      if(w>SIDE||h>SIDE||w*h>LIMIT) throw new Error('Choose a smaller image (up to 32 megapixels).');
      return [w,h];
    };
    if(type==='image/png'){
      if(bytes.length<33||!pngSignature.every((n,i)=>bytes[i]===n)||view.getUint32(8)!==13||ascii(12,4)!=='IHDR') return invalid();
      return bounded(view.getUint32(16),view.getUint32(20));
    }
    if(type==='image/jpeg'){
      if(bytes[0]!==255||bytes[1]!==216) return invalid();
      let i=2;
      while(i<bytes.length){
        if(bytes[i++]!==255) return invalid();
        while(bytes[i]===255) i++;
        const marker=bytes[i++];
        if(marker===0xda||marker===0xd9||i+2>bytes.length) break;
        const len=view.getUint16(i);
        if(len<2||i+len>bytes.length) return invalid();
        if(sof.has(marker)){
          if(len<8) return invalid();
          return bounded(view.getUint16(i+5),view.getUint16(i+3));
        }
        i+=len;
      }
      return invalid();
    }
    if(type==='image/webp'){
      if(bytes.length<20||ascii(0,4)!=='RIFF'||ascii(8,4)!=='WEBP'||view.getUint32(4,true)!==bytes.length-8) return invalid();
      const u24=p=>bytes[p]|(bytes[p+1]<<8)|(bytes[p+2]<<16);
      let box=null, size=null;
      for(let i=12;i+8<=bytes.length;){
        const type=ascii(i,4), length=view.getUint32(i+4,true), start=i+8;
        const end=start+length+(length%2);
        if(end>bytes.length) return invalid();
        if(type==='VP8X'){
          if(i!==12||length!==10) return invalid();
          if(bytes[start]&2) throw new Error('Choose a non-animated image.');
          box=bounded(1+u24(start+4),1+u24(start+7));
        }else if(type==='VP8L'){
          if(size||length<5||bytes[start]!==0x2f) return invalid();
          const bits=view.getUint32(start+1,true);
          size=bounded((bits&0x3fff)+1,((bits>>>14)&0x3fff)+1);
        }else if(type==='VP8 '){
          if(size||length<10||(bytes[start]&1)||bytes[start+3]!==0x9d||bytes[start+4]!==1||bytes[start+5]!==0x2a) return invalid();
          size=bounded(view.getUint16(start+6,true)&0x3fff,view.getUint16(start+8,true)&0x3fff);
        }else if(type==='ANIM'||type==='ANMF') throw new Error('Choose a non-animated image.');
        i=end;
      }
      if(!size||(box&&(box[0]!==size[0]||box[1]!==size[1]))) return invalid();
      return size;
    }
    return invalid();
  }
  if(typeof module==='object'&&module.exports) module.exports={checkAvatar};
  else globalThis.checkAvatarImage=checkAvatar;
})();
