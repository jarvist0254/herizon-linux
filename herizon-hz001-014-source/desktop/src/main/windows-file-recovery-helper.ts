import { Buffer } from "node:buffer";
import { createHash } from "node:crypto";
import { spawn as nodeSpawn, type ChildProcessWithoutNullStreams, type SpawnOptionsWithoutStdio } from "node:child_process";
import { gzipSync } from "node:zlib";
import { FileTransactionContractError, type FileFact } from "../shared/file-transaction-contracts";
import {
  RECOVERY_ROLES,
  parseFileRecoveryExecutionGrant,
  type FileRecoveryExecutionGrant,
  type RecoveryRole,
  type RecoveryState,
  type RecoveryStep
} from "./windows-file-recovery";
import type { FileRecoveryStepResult, WindowsFileRecoveryHelperSession } from "./windows-file-recovery-executor";

const QUERY_LIMIT = 18_000;
const OUTPUT_LIMIT = 65_536;
const CONTROL_LIMIT = 8_192;
const CONTENT_LIMIT = 1_048_576;
const CHUNK_LIMIT = 48 * 1024 - 512;
const CHUNKS_LIMIT = 23;
const READY = "HERIZON_FILE_RECOVERY_READY ";
const RESULT = "HERIZON_FILE_RECOVERY_STEP ";
const OBSERVED = "HERIZON_FILE_RECOVERY_OBSERVED ";
const ERROR = "HERIZON_FILE_RECOVERY_ERROR ";
const CLOSED = "HERIZON_FILE_RECOVERY_CLOSED ";
const HELPER_ID = /^[0-9a-f]{32}$/;

type SpawnAdapter = (
  command: string, args: readonly string[],
  options: SpawnOptionsWithoutStdio & { stdio: ["pipe", "pipe", "pipe"] }
) => ChildProcessWithoutNullStreams;

export class NativeFileRecoveryHelperError extends FileTransactionContractError {
  constructor(message: string, readonly errorCode: string, readonly mayHaveMutated: boolean) {
    super(message);
  }
}

const SCRIPT = String.raw`
$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

public sealed class RecoveryFact {
 public string sha256 {get;set;} public long bytes {get;set;}
 public string mtime_ns {get;set;} public string file_identity {get;set;}
}
public static class HerizonRecoveryNative {
 const uint READ=0x80000000,WRITE=0x40000000,DELETE=0x10000,SYNC=0x100000;
 const uint READATTR=0x80,LIST=1,SHARE_R=1,SHARE_W=2,OPEN=3,CREATE=1;
 const uint BACKUP=0x02000000,OPEN_REPARSE=0x00200000,REPARSE=0x400;
 const int RENAME=10,DISPOSITION=4,BASIC=0; const uint DUP=2;
 const long EPOCH=116444736000000000L;
 [StructLayout(LayoutKind.Sequential)] struct FT {public uint Low,High;}
 [StructLayout(LayoutKind.Sequential)] struct INFO {
  public uint Attr; public FT Create,Access,Write; public uint Volume,SizeHigh,SizeLow,Links,IndexHigh,IndexLow;
 }
 [StructLayout(LayoutKind.Sequential)] struct BASICINFO {
  public long Create,Access,Write,Change; public uint Attr;
 }
 [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
 static extern SafeFileHandle CreateFileW(string p,uint a,uint s,IntPtr sec,uint c,uint f,IntPtr t);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool GetFileInformationByHandle(SafeFileHandle h,out INFO i);
 [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern uint GetFinalPathNameByHandleW(SafeFileHandle h,StringBuilder p,uint n,uint f);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool DuplicateHandle(IntPtr sp,SafeFileHandle sh,IntPtr tp,out SafeFileHandle th,uint a,bool i,uint o);
 [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool SetFileInformationByHandle(SafeFileHandle h,int c,IntPtr p,uint n);
 [StructLayout(LayoutKind.Sequential)] struct IO_STATUS_BLOCK {public IntPtr Status,Information;}
 [DllImport("ntdll.dll")] static extern int NtSetInformationFile(SafeFileHandle h,out IO_STATUS_BLOCK s,IntPtr p,uint n,int c);
 [DllImport("ntdll.dll")] static extern uint RtlNtStatusToDosError(int s);

 static SafeFileHandle Open(string p,bool dir,bool create) {
  uint access=READ|READATTR|(dir?LIST:DELETE)|(create?WRITE:0);
  SafeFileHandle h=CreateFileW(p,access,dir?SHARE_R|SHARE_W:SHARE_R,IntPtr.Zero,create?CREATE:OPEN,
   OPEN_REPARSE|(dir?BACKUP:0),IntPtr.Zero);
  if(h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
  INFO i=Info(h); if((i.Attr&REPARSE)!=0){h.Dispose();throw new InvalidOperationException("reparse point refused");}
  return h;
 }
 public static SafeFileHandle OpenDirectory(string p){return Open(p,true,false);}
 public static SafeFileHandle OpenFile(string p){return Open(p,false,false);}
 public static SafeFileHandle TryOpenFile(string p){
  try{return OpenFile(p);}catch(Win32Exception e){if(e.NativeErrorCode==2||e.NativeErrorCode==3)return null;throw;}
 }
 public static SafeFileHandle CreateStage(string p){return Open(p,false,true);}
 static INFO Info(SafeFileHandle h){INFO i;if(!GetFileInformationByHandle(h,out i))throw new Win32Exception(Marshal.GetLastWin32Error());return i;}
 static SafeFileHandle CopyHandle(SafeFileHandle h){SafeFileHandle d;IntPtr p=GetCurrentProcess();if(!DuplicateHandle(p,h,p,out d,0,false,DUP))throw new Win32Exception(Marshal.GetLastWin32Error());return d;}
 public static string Identity(SafeFileHandle h){INFO i=Info(h);ulong n=((ulong)i.IndexHigh<<32)|i.IndexLow;return "fs:"+i.Volume.ToString("x")+":"+n.ToString("x");}
 public static string FinalPath(SafeFileHandle h){StringBuilder b=new StringBuilder(32768);uint n=GetFinalPathNameByHandleW(h,b,(uint)b.Capacity,0);if(n==0||n>=b.Capacity)throw new Win32Exception(Marshal.GetLastWin32Error());string p=b.ToString();return p.StartsWith(@"\\?\")?p.Substring(4):p;}
 public static RecoveryFact Describe(SafeFileHandle h){INFO i=Info(h);if((i.Attr&REPARSE)!=0||i.Links!=1)throw new InvalidOperationException("file identity is unsafe");string d;using(SafeFileHandle x=CopyHandle(h))using(FileStream s=new FileStream(x,FileAccess.Read,65536,false))using(SHA256 q=SHA256.Create()){s.Position=0;d=BitConverter.ToString(q.ComputeHash(s)).Replace("-","").ToLowerInvariant();}ulong t=((ulong)i.Write.High<<32)|i.Write.Low;decimal ns=((decimal)t-EPOCH)*100m;long z=((long)i.SizeHigh<<32)|i.SizeLow;return new RecoveryFact{sha256=d,bytes=z,mtime_ns=Decimal.Truncate(ns).ToString(System.Globalization.CultureInfo.InvariantCulture),file_identity=Identity(h)};}
 public static void CopyExact(SafeFileHandle a,SafeFileHandle b){using(SafeFileHandle x=CopyHandle(a))using(SafeFileHandle y=CopyHandle(b))using(FileStream i=new FileStream(x,FileAccess.Read,65536,false))using(FileStream o=new FileStream(y,FileAccess.ReadWrite,65536,false)){if(i.Length>1048576)throw new InvalidOperationException("material exceeds bound");o.SetLength(0);i.Position=0;byte[] q=new byte[65536];int n;long z=0;while((n=i.Read(q,0,q.Length))>0){z+=n;if(z>1048576)throw new InvalidOperationException("material exceeds bound");o.Write(q,0,n);}o.Flush(true);}}
 public static void WriteExact(SafeFileHandle b,byte[] v){if(v==null||v.LongLength>1048576)throw new InvalidOperationException("material exceeds bound");using(SafeFileHandle y=CopyHandle(b))using(FileStream o=new FileStream(y,FileAccess.ReadWrite,65536,false)){o.SetLength(0);o.Write(v,0,v.Length);o.Flush(true);}}
 public static bool Absent(string p){using(SafeFileHandle h=TryOpenFile(p)){return h==null;}}
 public static void Rename(SafeFileHandle h,SafeFileHandle parent,string leaf){if(String.IsNullOrEmpty(leaf)||leaf.IndexOfAny(new[]{'\\','/',':'})>=0)throw new InvalidOperationException("leaf invalid");byte[] n=Encoding.Unicode.GetBytes(leaf);int ro=IntPtr.Size,lo=ro+IntPtr.Size,no=lo+4,z=no+n.Length+2;IntPtr b=Marshal.AllocHGlobal(z);try{for(int j=0;j<z;j++)Marshal.WriteByte(b,j,0);Marshal.WriteIntPtr(b,ro,parent.DangerousGetHandle());Marshal.WriteInt32(b,lo,n.Length);Marshal.Copy(n,0,new IntPtr(b.ToInt64()+no),n.Length);IO_STATUS_BLOCK s;int status=NtSetInformationFile(h,out s,b,(uint)z,RENAME);if(status<0){int e=(int)RtlNtStatusToDosError(status);if(e==80||e==183)throw new InvalidOperationException("destination collision");throw new Win32Exception(e);}}finally{Marshal.FreeHGlobal(b);}}
 public static void Delete(SafeFileHandle h){IntPtr b=Marshal.AllocHGlobal(1);try{Marshal.WriteByte(b,0,1);if(!SetFileInformationByHandle(h,DISPOSITION,b,1))throw new Win32Exception(Marshal.GetLastWin32Error());}finally{Marshal.FreeHGlobal(b);}h.Dispose();}
 public static string ReadLine(int max){StringBuilder b=new StringBuilder();while(true){int n=Console.In.Read();if(n<0)return b.Length==0?null:b.ToString();if(n==10)return b.ToString();if(n==13)continue;if(b.Length>=max)throw new InvalidOperationException("line too large");b.Append((char)n);}}
}
'@
function Keys($v,[string[]]$k){if($null-eq$v){throw'missing value'};$a=@($v.psobject.Properties.Name|Sort-Object);$b=@($k|Sort-Object);if(($a-join'|')-cne($b-join'|')){throw'fields invalid'}}
function Eq($a,$b){if($null-eq$a-or$null-eq$b){return $null-eq$a-and$null-eq$b};return [string]$a.sha256-ceq[string]$b.sha256-and[long]$a.bytes-eq[long]$b.bytes-and[string]$a.mtime_ns-ceq[string]$b.mtime_ns-and[string]$a.file_identity-ceq[string]$b.file_identity}
function FinalEq($h,[string]$p){if(([HerizonRecoveryNative]::FinalPath($h).TrimEnd('\')-ine$p.TrimEnd('\'))){throw'final path mismatch'}}
function Observe {
 if ($null -ne $expires -and [datetime]::UtcNow -gt $expires) { throw 'recovery grant expired' }
 $o=[ordered]@{};foreach($r in @('source','destination','stage','backup','quarantine')){$h=$handles[$r];if($null-eq$h){if($null-ne$bindings[$r]-and-not[HerizonRecoveryNative]::Absent([string]$bindings[$r].native_path)){throw('unknown '+$r+' artifact')};$o[$r]=$null}else{$o[$r]=[HerizonRecoveryNative]::Describe($h)}};return $o
}
function SameState($a,$b){foreach($r in @('source','destination','stage','backup','quarantine')){if(-not(Eq $a[$r] $b.$r)){return $false}};return $true}
function ReadContent($sid,$ordinal,$expected){$h=[HerizonRecoveryNative]::ReadLine(8192);if($null-eq$h){throw'material header missing'};$x=$h|ConvertFrom-Json;Keys $x @('schema_version','helper_session_id','anchor_digest','recovery_digest','ordinal','sha256','bytes','chunks');if([string]$x.schema_version-cne'herizon.files.recovery-content/v1'-or[string]$x.helper_session_id-cne$sid-or[string]$x.anchor_digest-cne[string]$query.anchor_digest-or[string]$x.recovery_digest-cne[string]$query.recovery_digest-or[int]$x.ordinal-ne$ordinal-or[string]$x.sha256-cne[string]$expected.sha256-or[long]$x.bytes-ne[long]$expected.bytes-or[int]$x.chunks-lt1-or[int]$x.chunks-gt23){throw'material header invalid'};$m=[IO.MemoryStream]::new();try{for($i=0;$i-lt[int]$x.chunks;$i++){$l=[HerizonRecoveryNative]::ReadLine(65536);$c=$l|ConvertFrom-Json;Keys $c @('schema_version','helper_session_id','anchor_digest','recovery_digest','ordinal','index','content_base64');if([string]$c.schema_version-cne'herizon.files.recovery-chunk/v1'-or[string]$c.helper_session_id-cne$sid-or[string]$c.anchor_digest-cne[string]$query.anchor_digest-or[string]$c.recovery_digest-cne[string]$query.recovery_digest-or[int]$c.ordinal-ne$ordinal-or[int]$c.index-ne$i){throw'material chunk invalid'};$v=[Convert]::FromBase64String([string]$c.content_base64);if($v.Length-gt48640-or[Convert]::ToBase64String($v)-cne[string]$c.content_base64){throw'material encoding invalid'};$m.Write($v,0,$v.Length);if($m.Length-gt1048576-or$m.Length-gt[long]$x.bytes){throw'material exceeds bound'}};$v=$m.ToArray();if($v.Length-ne[long]$x.bytes){throw'material length invalid'};$q=[Security.Cryptography.SHA256]::Create();try{$d=([BitConverter]::ToString($q.ComputeHash($v))).Replace('-','').ToLowerInvariant()}finally{$q.Dispose()};if($d-cne[string]$x.sha256){throw'material digest invalid'};return $v}finally{$m.Dispose()}}
$leases=[Collections.Generic.List[IDisposable]]::new();$handles=@{};$parents=@{};$bindings=@{};$done=$false;$err=$null;$mutated=$false;$sid=[Guid]::NewGuid().ToString('N')
try{
 $txt=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([string]$env:HERIZON_FILE_RECOVERY_QUERY_B64));if([Text.Encoding]::UTF8.GetByteCount($txt)-gt18000){throw'query too large'};$query=$txt|ConvertFrom-Json
 $observer=[string]$query.schema_version-ceq'herizon.files.recovery-observer-query/v1'
 if($observer){Keys $query @('schema_version','recovery_id','task_id','transaction_id','anchor_digest','recovery_digest','roots','bindings','expected_state','expires_at')}else{Keys $query @('schema_version','recovery_id','task_id','transaction_id','anchor_digest','recovery_digest','roots','bindings','initial_state','steps','expires_at');if([string]$query.schema_version-cne'herizon.files.recovery-helper-query/v1'){throw'query invalid'}}
 $expectedState=if($observer){$query.expected_state}else{$query.initial_state}
 $expires=[datetime]::ParseExact([string]$query.expires_at,'yyyy-MM-ddTHH:mm:ss.fffZ',[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::AssumeUniversal).ToUniversalTime()
 $rootHandles=@{};foreach($root in @($query.roots)){if($rootHandles.ContainsKey([string]$root.root_id)){throw'duplicate root'};$h=[HerizonRecoveryNative]::OpenDirectory([string]$root.root_path);$leases.Add($h);FinalEq $h ([string]$root.root_path);if([HerizonRecoveryNative]::Identity($h)-cne[string]$root.file_identity){throw'root identity mismatch'};$rootHandles[[string]$root.root_id]=$h}
 foreach($r in @('source','destination','stage','backup','quarantine')){$b=$query.bindings.$r;$bindings[$r]=$b;$handles[$r]=$null;if($null-eq$b){continue};$root=$query.roots|Where-Object{$_.root_id-ceq$b.root_id}|Select-Object -First 1;if($null-eq$root){throw'unknown role root'};$parent=$rootHandles[[string]$b.root_id];foreach($c in @($b.parent_components)){$p=[IO.Path]::Combine([string]$root.root_path,([string]$c.document_ref-replace'/','\'));$d=[HerizonRecoveryNative]::OpenDirectory($p);$leases.Add($d);FinalEq $d $p;if([HerizonRecoveryNative]::Identity($d)-cne[string]$c.file_identity){throw'component identity mismatch'};$parent=$d};$parents[$r]=$parent;$h=[HerizonRecoveryNative]::TryOpenFile([string]$b.native_path);$expected=$expectedState.$r;if($null-eq$expected){if($null-ne$h){$h.Dispose();throw('unknown '+$r+' artifact')}}else{if($null-eq$h){throw('missing '+$r+' artifact')};$leases.Add($h);FinalEq $h ([string]$b.native_path);if(-not(Eq ([HerizonRecoveryNative]::Describe($h)) $expected)){throw($r+' fact mismatch')};$handles[$r]=$h}}
 $initial=Observe;if(-not(SameState $initial $expectedState)){throw'initial state mismatch'}
 if($observer){Write-Output ('HERIZON_FILE_RECOVERY_OBSERVED '+([ordered]@{schema_version='herizon.files.recovery-observer-result/v1';helper_session_id=$sid;recovery_id=[string]$query.recovery_id;anchor_digest=[string]$query.anchor_digest;recovery_digest=[string]$query.recovery_digest;state=$initial}|ConvertTo-Json -Compress -Depth 9));$done=$true}else{
 Write-Output ('HERIZON_FILE_RECOVERY_READY '+([ordered]@{schema_version='herizon.files.recovery-helper-ready/v1';helper_session_id=$sid;recovery_id=[string]$query.recovery_id;anchor_digest=[string]$query.anchor_digest;recovery_digest=[string]$query.recovery_digest}|ConvertTo-Json -Compress))
 for($ordinal=0;$ordinal-lt@($query.steps).Count;$ordinal++){$line=[HerizonRecoveryNative]::ReadLine(8192);if($null-eq$line){throw'control closed'};$ctl=$line|ConvertFrom-Json;if([string]$ctl.schema_version-ceq'herizon.files.recovery-helper-abort/v1'){Keys $ctl @('schema_version','helper_session_id','anchor_digest','recovery_digest');$done=$true;break};Keys $ctl @('schema_version','helper_session_id','anchor_digest','recovery_digest','ordinal','step');if([string]$ctl.schema_version-cne'herizon.files.recovery-helper-step/v1'-or[string]$ctl.helper_session_id-cne$sid-or[string]$ctl.anchor_digest-cne[string]$query.anchor_digest-or[string]$ctl.recovery_digest-cne[string]$query.recovery_digest-or[int]$ctl.ordinal-ne$ordinal-or(($ctl.step|ConvertTo-Json -Compress)-cne($query.steps[$ordinal]|ConvertTo-Json -Compress))){throw'control lineage invalid'};$before=Observe;$step=$query.steps[$ordinal]
  if([string]$step.kind-ceq'stage_recovery_material'){$mutated=$true;$b=$bindings['stage'];if($null-eq$b-or$null-ne$handles['stage']-or-not[HerizonRecoveryNative]::Absent([string]$b.native_path)){throw'stage collision'};$h=[HerizonRecoveryNative]::CreateStage([string]$b.native_path);$leases.Add($h);$handles['stage']=$h;if([string]$step.material.kind-ceq'role'){$src=$handles[[string]$step.material.role];if($null-eq$src){throw'material role absent'};[HerizonRecoveryNative]::CopyExact($src,$h)}else{$v=ReadContent $sid $ordinal $step.material;[HerizonRecoveryNative]::WriteExact($h,$v)};$f=[HerizonRecoveryNative]::Describe($h);if([string]$f.sha256-cne[string]$step.material.sha256-or[long]$f.bytes-ne[long]$step.material.bytes){throw'stage material mismatch'}
  }elseif([string]$step.kind-ceq'rename_recovery_role'){$parts=([string]$step.transition).Split('_');$from=$parts[0];$to=$parts[2];$h=$handles[$from];if($null-eq$h-or$null-ne$handles[$to]-or$null-eq$bindings[$to]-or-not[HerizonRecoveryNative]::Absent([string]$bindings[$to].native_path)){throw'rename collision or state mismatch'};$mutated=$true;[HerizonRecoveryNative]::Rename($h,$parents[$to],[IO.Path]::GetFileName([string]$bindings[$to].native_path));FinalEq $h ([string]$bindings[$to].native_path);$handles[$to]=$h;$handles[$from]=$null
  }elseif([string]$step.kind-ceq'remove_recovery_role'){$r=[string]$step.role;$h=$handles[$r];if($null-eq$h){throw'removal role absent'};$mutated=$true;[HerizonRecoveryNative]::Delete($h);[void]$leases.Remove($h);$handles[$r]=$null;if(-not[HerizonRecoveryNative]::Absent([string]$bindings[$r].native_path)){throw'removal not observed'}
  }elseif([string]$step.kind-notin@('validate_recovery_state','verify_recovery_state')){throw'step invalid'}
  $after=Observe;Write-Output ('HERIZON_FILE_RECOVERY_STEP '+([ordered]@{schema_version='herizon.files.recovery-helper-step-result/v1';helper_session_id=$sid;recovery_id=[string]$query.recovery_id;anchor_digest=[string]$query.anchor_digest;recovery_digest=[string]$query.recovery_digest;ordinal=$ordinal;step=$step;before=$before;after=$after}|ConvertTo-Json -Compress -Depth 9));$mutated=$false
 }
 if(-not$done){$line=[HerizonRecoveryNative]::ReadLine(8192);$ctl=$line|ConvertFrom-Json;Keys $ctl @('schema_version','helper_session_id','anchor_digest','recovery_digest');if([string]$ctl.schema_version-cne'herizon.files.recovery-helper-close/v1'-or[string]$ctl.helper_session_id-cne$sid-or[string]$ctl.anchor_digest-cne[string]$query.anchor_digest-or[string]$ctl.recovery_digest-cne[string]$query.recovery_digest){throw'close invalid'}};$done=$true}
}catch{$code=if([string]$_.Exception.Message-match'collision'){'RECOVERY_COLLISION'}elseif([string]$_.Exception.Message-match'unknown|missing|mismatch|unsafe|reparse'){'RECOVERY_STATE_CONFLICT'}else{'NATIVE_RECOVERY_REJECTED'};$err=[ordered]@{schema_version='herizon.files.recovery-helper-error/v1';helper_session_id=$sid;recovery_id=if($null-eq$query){''}else{[string]$query.recovery_id};anchor_digest=if($null-eq$query){''}else{[string]$query.anchor_digest};recovery_digest=if($null-eq$query){''}else{[string]$query.recovery_digest};error_code=$code;may_have_mutated=[bool]$mutated}}
finally{for($i=$leases.Count-1;$i-ge0;$i--){try{$leases[$i].Dispose()}catch{}}}
if($done){Write-Output ('HERIZON_FILE_RECOVERY_CLOSED '+([ordered]@{schema_version='herizon.files.recovery-helper-closed/v1';helper_session_id=$sid;recovery_id=[string]$query.recovery_id;anchor_digest=[string]$query.anchor_digest;recovery_digest=[string]$query.recovery_digest}|ConvertTo-Json -Compress))}elseif($null-ne$err){Write-Output ('HERIZON_FILE_RECOVERY_ERROR '+($err|ConvertTo-Json -Compress))}
`;

const SCRIPT_B64 = gzipSync(Buffer.from(SCRIPT, "utf8"), { level: 9 }).toString("base64");
const LOADER = String.raw`$b=[Convert]::FromBase64String($env:HERIZON_FILE_RECOVERY_SCRIPT_GZIP_B64);$m=[IO.MemoryStream]::new($b);$g=[IO.Compression.GzipStream]::new($m,[IO.Compression.CompressionMode]::Decompress);$r=[IO.StreamReader]::new($g,[Text.Encoding]::UTF8);& ([scriptblock]::Create($r.ReadToEnd()))`;

function encodeQuery(value: Record<string, unknown>): string {
  return Buffer.from(JSON.stringify(value), "utf8").toString("base64");
}

function executionQuery(grant: FileRecoveryExecutionGrant): string {
  return encodeQuery({
    schema_version: "herizon.files.recovery-helper-query/v1",
    recovery_id: grant.recovery_id, task_id: grant.task_id,
    transaction_id: grant.transaction_id, anchor_digest: grant.anchor_digest,
    recovery_digest: grant.recovery_digest,
    roots: grant.roots, bindings: grant.bindings,
    initial_state: grant.initial_state, steps: grant.steps, expires_at: grant.expires_at
  });
}

function observationQuery(grant: FileRecoveryExecutionGrant, expected: RecoveryState): string {
  return encodeQuery({
    schema_version: "herizon.files.recovery-observer-query/v1",
    recovery_id: grant.recovery_id, task_id: grant.task_id,
    transaction_id: grant.transaction_id, anchor_digest: grant.anchor_digest,
    recovery_digest: grant.recovery_digest,
    roots: grant.roots, bindings: grant.bindings,
    expected_state: expected, expires_at: grant.expires_at
  });
}

function environment(encoded: string): NodeJS.ProcessEnv {
  if (Buffer.byteLength(Buffer.from(encoded, "base64")) > QUERY_LIMIT || encoded.length > 25_000) {
    throw new FileTransactionContractError("File recovery helper query is too large");
  }
  return {
    SystemRoot: process.env.SystemRoot ?? "C:\\Windows",
    HERIZON_FILE_RECOVERY_QUERY_B64: encoded,
    HERIZON_FILE_RECOVERY_SCRIPT_GZIP_B64: SCRIPT_B64
  };
}

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new FileTransactionContractError(`${label} is invalid`);
  return value as Record<string, unknown>;
}
function keys(value: Record<string, unknown>, expected: readonly string[], label: string): void {
  const actual = Object.keys(value).sort(), wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) throw new FileTransactionContractError(`${label} fields are invalid`);
}
function fact(value: unknown, label: string): FileFact {
  const item = object(value, label); keys(item, ["sha256", "bytes", "mtime_ns", "file_identity"], label);
  if (typeof item.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(item.sha256)
    || !Number.isInteger(item.bytes) || (item.bytes as number) < 0 || (item.bytes as number) > CONTENT_LIMIT
    || typeof item.mtime_ns !== "string" || !/^(?:0|[1-9][0-9]{0,19})$/.test(item.mtime_ns)
    || typeof item.file_identity !== "string" || !/^fs:[0-9a-f]+:[0-9a-f]+$/.test(item.file_identity)) {
    throw new FileTransactionContractError(`${label} is invalid`);
  }
  return item as unknown as FileFact;
}
function state(value: unknown, label: string): RecoveryState {
  const item = object(value, label); keys(item, RECOVERY_ROLES, label);
  return Object.fromEntries(RECOVERY_ROLES.map((role) => [role, item[role] === null ? null : fact(item[role], `${label}.${role}`)])) as RecoveryState;
}
function reader(child: ChildProcessWithoutNullStreams) {
  let buffer = "", failure: Error | null = null;
  const lines: string[] = [], waiters: Array<{ resolve(v: string): void; reject(e: Error): void }> = [];
  const fail = (error: Error) => { if (failure) return; failure = error; for (const waiter of waiters.splice(0)) waiter.reject(error); };
  child.stdout.on("data", (chunk: unknown) => {
    if (failure) return; buffer += Buffer.from(chunk as Uint8Array).toString("utf8");
    if (Buffer.byteLength(buffer) > OUTPUT_LIMIT) return fail(new FileTransactionContractError("File recovery helper output is too large"));
    for (;;) { const index = buffer.indexOf("\n"); if (index < 0) break; const line = buffer.slice(0, index).replace(/\r$/, ""); buffer = buffer.slice(index + 1); const waiter = waiters.shift(); if (waiter) waiter.resolve(line); else lines.push(line); }
  });
  child.once("error", () => fail(new FileTransactionContractError("File recovery helper failed")));
  child.once("close", () => fail(new FileTransactionContractError("File recovery helper exited")));
  return { next(timeout: number): Promise<string> { if (failure) return Promise.reject(failure); if (lines.length) return Promise.resolve(lines.shift()!); return new Promise((resolve, reject) => { const waiter = { resolve: (v: string) => { clearTimeout(timer); resolve(v); }, reject: (e: Error) => { clearTimeout(timer); reject(e); } }; waiters.push(waiter); const timer = setTimeout(() => { const i = waiters.indexOf(waiter); if (i >= 0) waiters.splice(i, 1); reject(new FileTransactionContractError("File recovery helper timeout")); }, timeout); timer.unref?.(); }); } };
}

function payload(line: string, prefix: string, grant: FileRecoveryExecutionGrant, session?: string): Record<string, unknown> {
  if (line.startsWith(ERROR)) {
    const item = object(JSON.parse(line.slice(ERROR.length)), "File recovery helper error");
    keys(item, ["schema_version", "helper_session_id", "recovery_id", "anchor_digest", "recovery_digest", "error_code", "may_have_mutated"], "File recovery helper error");
    if (item.schema_version !== "herizon.files.recovery-helper-error/v1" || item.recovery_id !== grant.recovery_id
      || item.anchor_digest !== grant.anchor_digest || item.recovery_digest !== grant.recovery_digest
      || typeof item.error_code !== "string" || typeof item.may_have_mutated !== "boolean") throw new FileTransactionContractError("File recovery helper error lineage is invalid");
    throw new NativeFileRecoveryHelperError(`File recovery helper rejected: ${item.error_code}`, item.error_code, item.may_have_mutated);
  }
  if (!line.startsWith(prefix)) throw new FileTransactionContractError("File recovery helper prefix is invalid");
  const item = object(JSON.parse(line.slice(prefix.length)), "File recovery helper message");
  if (session !== undefined && item.helper_session_id !== session) throw new FileTransactionContractError("File recovery helper session changed");
  return item;
}

export async function startWindowsFileRecoveryHelper(
  grant: FileRecoveryExecutionGrant,
  options: { spawn?: SpawnAdapter; readyTimeoutMs?: number; stepTimeoutMs?: number; closeTimeoutMs?: number } = {}
): Promise<WindowsFileRecoveryHelperSession> {
  grant = parseFileRecoveryExecutionGrant(grant);
  const spawn = options.spawn ?? (nodeSpawn as SpawnAdapter);
  const powershell = `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`;
  const child = spawn(powershell, ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", LOADER], {
    shell: false, windowsHide: true, detached: false,
    cwd: process.env.SystemRoot ?? "C:\\Windows", env: environment(executionQuery(grant)),
    stdio: ["pipe", "pipe", "pipe"]
  });
  const output = reader(child);
  const ready = payload(await output.next(options.readyTimeoutMs ?? 15_000), READY, grant);
  keys(ready, ["schema_version", "helper_session_id", "recovery_id", "anchor_digest", "recovery_digest"], "File recovery helper ready");
  if (ready.schema_version !== "herizon.files.recovery-helper-ready/v1" || typeof ready.helper_session_id !== "string"
    || !HELPER_ID.test(ready.helper_session_id) || ready.recovery_id !== grant.recovery_id
    || ready.anchor_digest !== grant.anchor_digest || ready.recovery_digest !== grant.recovery_digest) {
    child.kill(); throw new FileTransactionContractError("File recovery helper ready lineage is invalid");
  }
  const session = ready.helper_session_id;
  let next = 0, closed = false;
  return {
    helperSessionId: session,
    async runStep(ordinal, step, content) {
      if (closed || ordinal !== next || JSON.stringify(step) !== JSON.stringify(grant.steps[ordinal])) throw new FileTransactionContractError("File recovery helper step order is invalid");
      const control = JSON.stringify({ schema_version: "herizon.files.recovery-helper-step/v1", helper_session_id: session, anchor_digest: grant.anchor_digest, recovery_digest: grant.recovery_digest, ordinal, step });
      if (Buffer.byteLength(control) > CONTROL_LIMIT) throw new FileTransactionContractError("File recovery helper control is too large");
      child.stdin.write(control + "\n");
      if (step.kind === "stage_recovery_material" && step.material.kind === "content") {
        if (!content) throw new FileTransactionContractError("File recovery content is required");
        const bytes = Buffer.from(content), chunks = Math.max(1, Math.ceil(bytes.length / CHUNK_LIMIT));
        if (bytes.length !== step.material.bytes || createHash("sha256").update(bytes).digest("hex") !== step.material.sha256 || chunks > CHUNKS_LIMIT) throw new FileTransactionContractError("File recovery content does not match its grant");
        child.stdin.write(JSON.stringify({ schema_version: "herizon.files.recovery-content/v1", helper_session_id: session, anchor_digest: grant.anchor_digest, recovery_digest: grant.recovery_digest, ordinal, sha256: step.material.sha256, bytes: bytes.length, chunks }) + "\n");
        for (let index = 0; index < chunks; index++) child.stdin.write(JSON.stringify({ schema_version: "herizon.files.recovery-chunk/v1", helper_session_id: session, anchor_digest: grant.anchor_digest, recovery_digest: grant.recovery_digest, ordinal, index, content_base64: bytes.subarray(index * CHUNK_LIMIT, Math.min(bytes.length, (index + 1) * CHUNK_LIMIT)).toString("base64") }) + "\n");
      }
      try {
        const item = payload(await output.next(options.stepTimeoutMs ?? 5_000), RESULT, grant, session);
        keys(item, ["schema_version", "helper_session_id", "recovery_id", "anchor_digest", "recovery_digest", "ordinal", "step", "before", "after"], "File recovery helper step");
        if (item.schema_version !== "herizon.files.recovery-helper-step-result/v1" || item.recovery_id !== grant.recovery_id || item.anchor_digest !== grant.anchor_digest || item.recovery_digest !== grant.recovery_digest || item.ordinal !== ordinal || JSON.stringify(item.step) !== JSON.stringify(step)) throw new FileTransactionContractError("File recovery helper step lineage is invalid");
        next += 1; return { ordinal, step, before: state(item.before, "File recovery helper before"), after: state(item.after, "File recovery helper after") };
      } catch (error) {
        if (step.kind !== "validate_recovery_state" && step.kind !== "verify_recovery_state") throw new NativeFileRecoveryHelperError("File recovery mutation outcome is uncertain", error instanceof NativeFileRecoveryHelperError ? error.errorCode : "NATIVE_RECOVERY_STEP_UNCERTAIN", true);
        throw error;
      }
    },
    async close() {
      if (closed) return; closed = true;
      child.stdin.write(JSON.stringify({ schema_version: next === grant.steps.length ? "herizon.files.recovery-helper-close/v1" : "herizon.files.recovery-helper-abort/v1", helper_session_id: session, anchor_digest: grant.anchor_digest, recovery_digest: grant.recovery_digest }) + "\n"); child.stdin.end();
      const item = payload(await output.next(options.closeTimeoutMs ?? 2_000), CLOSED, grant, session);
      keys(item, ["schema_version", "helper_session_id", "recovery_id", "anchor_digest", "recovery_digest"], "File recovery helper close");
      if (item.schema_version !== "herizon.files.recovery-helper-closed/v1") { child.kill(); throw new FileTransactionContractError("File recovery helper close is invalid"); }
    }
  };
}

export async function observeWindowsFileRecoveryState(
  grant: FileRecoveryExecutionGrant,
  expected: RecoveryState
): Promise<RecoveryState> {
  grant = parseFileRecoveryExecutionGrant(grant);
  const expectedState = state(expected, "File recovery observer expected state");
  const powershell = `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`;
  const child = nodeSpawn(powershell, ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", LOADER], {
    shell: false, windowsHide: true, detached: false,
    cwd: process.env.SystemRoot ?? "C:\\Windows",
    env: environment(observationQuery(grant, expectedState)),
    stdio: ["pipe", "pipe", "pipe"]
  });
  child.stdin.end();
  const output = reader(child);
  const item = payload(await output.next(15_000), OBSERVED, grant);
  keys(item, ["schema_version", "helper_session_id", "recovery_id", "anchor_digest", "recovery_digest", "state"], "File recovery observer result");
  if (item.schema_version !== "herizon.files.recovery-observer-result/v1"
    || typeof item.helper_session_id !== "string" || !HELPER_ID.test(item.helper_session_id)
    || item.recovery_id !== grant.recovery_id || item.anchor_digest !== grant.anchor_digest
    || item.recovery_digest !== grant.recovery_digest) {
    child.kill();
    throw new FileTransactionContractError("File recovery observer lineage is invalid");
  }
  const observed = state(item.state, "File recovery observer state");
  if (JSON.stringify(observed) !== JSON.stringify(expectedState)) {
    throw new FileTransactionContractError("File recovery observer state does not match");
  }
  const closed = payload(await output.next(2_000), CLOSED, grant, item.helper_session_id as string);
  keys(closed, ["schema_version", "helper_session_id", "recovery_id", "anchor_digest", "recovery_digest"], "File recovery observer close");
  if (closed.schema_version !== "herizon.files.recovery-helper-closed/v1"
    || closed.recovery_id !== grant.recovery_id || closed.anchor_digest !== grant.anchor_digest
    || closed.recovery_digest !== grant.recovery_digest) {
    child.kill();
    throw new FileTransactionContractError("File recovery observer close is invalid");
  }
  return observed;
}
