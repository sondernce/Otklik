/* Resize locally before sending. Canvas preserves proportions and omits source metadata. */
'use strict';
window.PhotoUpload = (() => {
 const MAX_FILE=12*1024*1024,MAX_BYTES=256*1024,MAX_EDGE=1024,MAX_PIXELS=24*1000*1000;
 const types=['image/png','image/jpeg','image/webp'];
 async function encode(file){
  if(!file||!types.includes(file.type)||!file.size||file.size>MAX_FILE)throw Error('Выберите PNG, JPEG или WebP до 12 МБ.');
  const source=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=()=>reject(Error('Не удалось прочитать фото. Выберите файл ещё раз.'));reader.readAsDataURL(file);});
  const image=await new Promise((resolve,reject)=>{const image=new Image();image.onload=()=>resolve(image);image.onerror=()=>reject(Error('Не удалось открыть фото. Выберите другой файл.'));image.src=source;});
  const width=image.naturalWidth,height=image.naturalHeight;
  if(!width||!height||width*height>MAX_PIXELS)throw Error('Фото слишком большое. Выберите изображение до 24 мегапикселей.');
  const canvas=document.createElement('canvas'),context=canvas.getContext('2d');
  if(!context)throw Error('Не удалось подготовить фото. Попробуйте другой браузер.');
  for(const edge of [MAX_EDGE,768,512]){
   const scale=Math.min(1,edge/Math.max(width,height));
   canvas.width=Math.max(1,Math.round(width*scale));canvas.height=Math.max(1,Math.round(height*scale));
   context.drawImage(image,0,0,canvas.width,canvas.height);
   for(const quality of [.86,.74,.6,.45]){
    const result=canvas.toDataURL('image/webp',quality),encoded=result.split(',')[1];
    const bytes=encoded.length*3/4-(encoded.endsWith('==')?2:encoded.endsWith('=')?1:0);
    if(/^data:image\/(webp|png);base64,/.test(result)&&bytes<=MAX_BYTES)return result;
   }
  }
  throw Error('Не удалось уменьшить фото. Выберите другой файл.');
 }
 return {encode};
})();
