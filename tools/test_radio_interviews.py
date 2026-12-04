"""Radio catalogue isolation and shared player routing, without real playback."""
from pathlib import Path
import subprocess

ROOT=Path(__file__).resolve().parents[1]
TEST=r'''
const {readFileSync}=require('node:fs'),assert=require('node:assert/strict'),vm=require('node:vm');
const source=readFileSync('app.js','utf8').replace(/\}\)\(\);\s*$/,`
globalThis.test={state,normalizeGuestVideos,normalizeGuestChapters,guestChapterRuns,guestDetailUrl,getSubtitleCoverage,loadVtt,route,setView(fn){showPlayerView=fn;}};
})();`);
const nodes=new Map(),fetches=[],calls=[],window={location:{search:''}};
const context={window,URLSearchParams,document:{addEventListener(){},getElementById(id){if(!nodes.has(id))nodes.set(id,{classList:{remove(){},toggle(){}},replaceChildren(){}});return nodes.get(id);}},async fetch(path){fetches.push(path);return {ok:true,text:async()=>readFileSync(path,'utf8')};}};
vm.runInNewContext(source,context);const app=context.test;
const records=JSON.parse(readFileSync('data/radio-videos.json','utf8'));
assert.equal(records.length,1);const record=records[0];assert.equal(record.youtubeId,'jfChPRp01bE');
assert.match(record.title,/Double the Excitement/);assert.match(record.title,/Yejun.*Noah.*Eunseok.*Anton/);
assert.equal(record.creatorUrl,'https://www.youtube.com/channel/UCSG0f3bvUvbSle58ETp9z2w');
app.state.radioVideos=app.normalizeGuestVideos(records,[]);
app.state.guests=app.normalizeGuestVideos(JSON.parse(readFileSync('data/guest-videos.json','utf8')),[]);
assert.equal(app.state.guests.has(record.youtubeId),false);
assert.equal(app.getSubtitleCoverage(record.youtubeId),'radio');
assert.equal(app.guestDetailUrl(record.youtubeId),'radio-interviews.html?v=jfChPRp01bE');
assert.equal(app.normalizeGuestVideos(records,[{youtubeId:record.youtubeId}]).size,0);
app.state.guestChapters=app.normalizeGuestChapters(JSON.parse(readFileSync('data/radio-chapters.json','utf8')));
const chapters=app.state.guestChapters.get(record.youtubeId),guest=app.state.radioVideos.get(record.youtubeId);
assert.equal(chapters.length,13);app.setView((...args)=>calls.push(args));
for(const chapter of chapters){
 const run=app.guestChapterRuns(guest,chapter)[0];assert.equal(run.endSeconds,2959);
 window.location.search=`?v=${record.youtubeId}&chapter=${chapter.startSeconds}&t=${run.startSeconds}`;
 app.route();const [video,start,,end]=calls.pop();assert.equal(video.youtubeId,record.youtubeId);assert.equal(start,chapter.startSeconds);assert.equal(end,2959);
}
const vtt=readFileSync(`radio-subtitles/${record.youtubeId}.vtt`,'utf8');
assert.ok(vtt.startsWith('WEBVTT\n\n'));assert.ok(vtt.includes('Noah'));assert.ok(vtt.includes('hyung'));
assert.ok(!/[가-힣]/.test(vtt));assert.ok(!vtt.includes('WEBVTT\n\n\n'));
for(const page of ['index.html','highlights.html','creator-reactions.html','fan-edits.html'])assert.ok(readFileSync(page,'utf8').includes('href="radio-interviews.html"'));
assert.ok(readFileSync('radio-interviews.html','utf8').includes('data-catalog="radio"'));
(async()=>{await app.loadVtt(record.youtubeId);assert.equal(fetches.pop(),`radio-subtitles/${record.youtubeId}.vtt`);assert.ok(app.state.cues.length>300);console.log('PASS: radio isolation, translated title, channel credit, 13 chapters, uninterrupted playback and correct English VTT.');})().catch(error=>{console.error(error);process.exit(1)});
'''

if __name__=='__main__':
    raise SystemExit(subprocess.run(['node','-e',TEST],cwd=ROOT).returncode)
