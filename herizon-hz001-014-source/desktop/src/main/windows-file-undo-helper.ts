import { Buffer } from "node:buffer";
import { createHash } from "node:crypto";
import { gzipSync } from "node:zlib";
import {
  spawn as nodeSpawn,
  type ChildProcessWithoutNullStreams,
  type SpawnOptionsWithoutStdio
} from "node:child_process";
import {
  FileTransactionContractError,
  type FileFact
} from "../shared/file-transaction-contracts";
import type { FileUndoExecutionGrant } from "./windows-file-undo";
import type {
  FileUndoEvidence,
  NativeFileUndoStepKind,
  NativeFileUndoStepResult,
  WindowsFileUndoHelperSession
} from "./windows-file-undo-executor";

const MAX_QUERY_BYTES = 20_000;
const MAX_PROTOCOL_BYTES = 65_536;
const MAX_CONTROL_BYTES = 8192;
const MAX_EDIT_BYTES = 1_000_000;
const MAX_EDIT_CHUNK_BYTES = 48 * 1024 - 512;
const MAX_EDIT_CHUNKS = 21;
const READY_PREFIX = "HERIZON_FILE_UNDO_READY ";
const STEP_PREFIX = "HERIZON_FILE_UNDO_STEP ";
const ERROR_PREFIX = "HERIZON_FILE_UNDO_ERROR ";
const CLOSED_PREFIX = "HERIZON_FILE_UNDO_CLOSED ";
const DIGEST = /^[0-9a-f]{64}$/;
const HELPER_ID = /^[0-9a-f]{32}$/;
const FILE_IDENTITY = /^fs:[0-9a-f]+:[0-9a-f]+$/;
const UNSIGNED = /^(?:0|[1-9][0-9]{0,19})$/;

type SpawnAdapter = (
  command: string,
  args: readonly string[],
  options: SpawnOptionsWithoutStdio & { stdio: ["pipe", "pipe", "pipe"] }
) => ChildProcessWithoutNullStreams;

export class NativeFileUndoHelperError extends FileTransactionContractError {
  constructor(
    message: string,
    readonly errorCode: string,
    readonly mayHaveMutated: boolean
  ) {
    super(message);
  }
}

/*
 * The helper receives bounded, server-derived paths through its environment,
 * never through the command line. It opens every namespace component relative
 * to an already-held parent handle and refuses reparse points.
 */
const FILE_UNDO_SCRIPT = String.raw`
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

public sealed class HerizonUndoFact {
    public string sha256 { get; set; }
    public long bytes { get; set; }
    public string mtime_ns { get; set; }
    public string file_identity { get; set; }
}

public static class HerizonNativeFileUndo {
    private const uint GENERIC_READ = 0x80000000;
    private const uint GENERIC_WRITE = 0x40000000;
    private const uint DELETE = 0x00010000;
    private const uint SYNCHRONIZE = 0x00100000;
    private const uint FILE_LIST_DIRECTORY = 0x00000001;
    private const uint FILE_READ_ATTRIBUTES = 0x00000080;
    private const uint FILE_SHARE_READ = 0x00000001;
    private const uint FILE_SHARE_WRITE = 0x00000002;
    private const uint FILE_SHARE_DELETE = 0x00000004;
    private const uint OPEN_EXISTING = 3;
    private const uint FILE_ATTRIBUTE_NORMAL = 0x00000080;
    private const uint FILE_ATTRIBUTE_HIDDEN = 0x00000002;
    private const uint FILE_ATTRIBUTE_TEMPORARY = 0x00000100;
    private const uint FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400;
    private const uint FILE_OPEN = 1;
    private const uint FILE_CREATE = 2;
    private const uint FILE_DIRECTORY_FILE = 0x00000001;
    private const uint FILE_NON_DIRECTORY_FILE = 0x00000040;
    private const uint FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020;
    private const uint FILE_OPEN_FOR_BACKUP_INTENT = 0x00004000;
    private const uint FILE_OPEN_REPARSE_POINT = 0x00200000;
    private const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;
    private const uint FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000;
    private const uint OBJ_CASE_INSENSITIVE = 0x00000040;
    private const uint DUPLICATE_SAME_ACCESS = 0x00000002;
    private const int FILE_RENAME_INFORMATION_CLASS = 10;
    private const int FILE_RENAME_INFORMATION_EX_CLASS = 65;
    private const uint FILE_RENAME_FLAG_REPLACE_IF_EXISTS = 0x00000001;
    private const uint FILE_RENAME_FLAG_POSIX_SEMANTICS = 0x00000002;
    private const int FILE_DISPOSITION_INFO_CLASS = 4;
    private const int FILE_BASIC_INFO_CLASS = 0;
    private const long WINDOWS_TO_UNIX_100NS = 116444736000000000L;

    [StructLayout(LayoutKind.Sequential)]
    private struct UNICODE_STRING {
        public ushort Length; public ushort MaximumLength; public IntPtr Buffer;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct OBJECT_ATTRIBUTES {
        public int Length; public IntPtr RootDirectory; public IntPtr ObjectName;
        public uint Attributes; public IntPtr SecurityDescriptor; public IntPtr SecurityQualityOfService;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct IO_STATUS_BLOCK { public IntPtr Status; public UIntPtr Information; }
    [StructLayout(LayoutKind.Sequential)]
    private struct FILETIME { public uint Low; public uint High; }
    [StructLayout(LayoutKind.Sequential)]
    private struct BY_HANDLE_FILE_INFORMATION {
        public uint Attributes; public FILETIME CreationTime; public FILETIME LastAccessTime;
        public FILETIME LastWriteTime; public uint VolumeSerial; public uint FileSizeHigh;
        public uint FileSizeLow; public uint NumberOfLinks; public uint FileIndexHigh; public uint FileIndexLow;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct FILE_BASIC_INFO {
        public long CreationTime; public long LastAccessTime;
        public long LastWriteTime; public long ChangeTime;
        public uint FileAttributes;
    }

    [DllImport("ntdll.dll")]
    private static extern int NtCreateFile(
        out IntPtr fileHandle, uint desiredAccess, ref OBJECT_ATTRIBUTES objectAttributes,
        out IO_STATUS_BLOCK ioStatusBlock, IntPtr allocationSize, uint fileAttributes,
        uint shareAccess, uint createDisposition, uint createOptions, IntPtr eaBuffer, uint eaLength);
    [DllImport("ntdll.dll")]
    private static extern uint RtlNtStatusToDosError(int status);
    [DllImport("ntdll.dll")]
    private static extern int NtSetInformationFile(
        SafeFileHandle fileHandle, out IO_STATUS_BLOCK ioStatusBlock,
        IntPtr fileInformation, uint length, int fileInformationClass);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(
        string name, uint access, uint share, IntPtr security, uint creation,
        uint flags, IntPtr template);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CopyFileW(
        string existingFileName, string newFileName, bool failIfExists);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandle(
        SafeFileHandle handle, out BY_HANDLE_FILE_INFORMATION information);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetFinalPathNameByHandleW(
        SafeFileHandle handle, StringBuilder path, uint length, uint flags);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool DuplicateHandle(
        IntPtr sourceProcess, SafeFileHandle sourceHandle, IntPtr targetProcess,
        out SafeFileHandle targetHandle, uint desiredAccess, bool inheritHandle, uint options);
    [DllImport("kernel32.dll")]
    private static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetFileInformationByHandle(
        SafeFileHandle handle, int informationClass, IntPtr information, uint bufferSize);

    private static void ValidateLeaf(string leaf) {
        if (String.IsNullOrEmpty(leaf) || leaf.Length > 255 || leaf == "." || leaf == ".." ||
            leaf.IndexOf('\\') >= 0 || leaf.IndexOf('/') >= 0 || leaf.IndexOf(':') >= 0 ||
            leaf.EndsWith(" ", StringComparison.Ordinal) || leaf.EndsWith(".", StringComparison.Ordinal))
            throw new InvalidOperationException("component name invalid");
        foreach (char value in leaf)
            if (value < 32 || value == 127) throw new InvalidOperationException("component name invalid");
    }

    public static SafeFileHandle OpenRoot(string path) {
        SafeFileHandle handle = CreateFileW(
            path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero,
            OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, IntPtr.Zero);
        if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
        return handle;
    }

    private static SafeFileHandle OpenRelative(
        SafeFileHandle parent, string leaf, bool directory, bool deleteAccess,
        bool writeAccess, bool create, uint fileAttributes) {
        ValidateLeaf(leaf);
        IntPtr nameBuffer = Marshal.StringToHGlobalUni(leaf);
        IntPtr unicodeBuffer = IntPtr.Zero;
        try {
            UNICODE_STRING name = new UNICODE_STRING();
            name.Length = checked((ushort)(leaf.Length * 2));
            name.MaximumLength = checked((ushort)((leaf.Length + 1) * 2));
            name.Buffer = nameBuffer;
            unicodeBuffer = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(UNICODE_STRING)));
            Marshal.StructureToPtr(name, unicodeBuffer, false);
            OBJECT_ATTRIBUTES attributes = new OBJECT_ATTRIBUTES();
            attributes.Length = Marshal.SizeOf(typeof(OBJECT_ATTRIBUTES));
            attributes.RootDirectory = parent.DangerousGetHandle();
            attributes.ObjectName = unicodeBuffer;
            attributes.Attributes = OBJ_CASE_INSENSITIVE;
            uint access = SYNCHRONIZE | FILE_READ_ATTRIBUTES;
            if (directory) access |= FILE_LIST_DIRECTORY; else access |= GENERIC_READ;
            if (!directory && (create || writeAccess)) access |= GENERIC_WRITE;
            if (!directory && create) access |= DELETE;
            else if (!directory && deleteAccess) access |= DELETE;
            uint options = FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT |
                FILE_OPEN_FOR_BACKUP_INTENT | (directory ? FILE_DIRECTORY_FILE : FILE_NON_DIRECTORY_FILE);
            IO_STATUS_BLOCK ioStatus; IntPtr raw;
            int status = NtCreateFile(
                out raw, access, ref attributes, out ioStatus, IntPtr.Zero, fileAttributes,
                directory ? FILE_SHARE_READ | FILE_SHARE_WRITE : FILE_SHARE_READ,
                create ? FILE_CREATE : FILE_OPEN, options, IntPtr.Zero, 0);
            if (status < 0) throw new Win32Exception((int)RtlNtStatusToDosError(status));
            return new SafeFileHandle(raw, true);
        } finally {
            if (unicodeBuffer != IntPtr.Zero) Marshal.FreeHGlobal(unicodeBuffer);
            Marshal.FreeHGlobal(nameBuffer);
        }
    }

    public static SafeFileHandle OpenDirectory(SafeFileHandle parent, string leaf) {
        return OpenRelative(parent, leaf, true, false, false, false, 0);
    }
    public static SafeFileHandle OpenFile(SafeFileHandle parent, string leaf, bool deleteAccess) {
        return OpenRelative(parent, leaf, false, deleteAccess, false, false, 0);
    }
    public static SafeFileHandle OpenWritableFile(SafeFileHandle parent, string leaf) {
        return OpenRelative(parent, leaf, false, true, true, false, 0);
    }
    public static SafeFileHandle CreateStage(SafeFileHandle parent, string leaf) {
        return OpenRelative(parent, leaf, false, true, true, true,
            FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_TEMPORARY);
    }
    public static SafeFileHandle CloneMetadataStage(
        string sourcePath, SafeFileHandle parent, string leaf) {
        ValidateLeaf(leaf);
        string destinationPath = Path.Combine(FinalPath(parent), leaf);
        if (!CopyFileW(sourcePath, destinationPath, true)) {
            int code = Marshal.GetLastWin32Error();
            if (code == 80 || code == 183)
                throw new InvalidOperationException("undo artifact collision");
            throw new Win32Exception(code);
        }
        return OpenWritableFile(parent, leaf);
    }
    public static SafeFileHandle TryOpenFile(SafeFileHandle parent, string leaf, bool deleteAccess) {
        try { return OpenFile(parent, leaf, deleteAccess); }
        catch (Win32Exception error) {
            if (error.NativeErrorCode == 2 || error.NativeErrorCode == 3) return null;
            throw;
        }
    }

    private static BY_HANDLE_FILE_INFORMATION Information(SafeFileHandle handle) {
        BY_HANDLE_FILE_INFORMATION information;
        if (!GetFileInformationByHandle(handle, out information))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return information;
    }
    public static bool IsReparse(SafeFileHandle handle) {
        return (Information(handle).Attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
    }
    public static string Identity(SafeFileHandle handle) {
        BY_HANDLE_FILE_INFORMATION information = Information(handle);
        ulong index = ((ulong)information.FileIndexHigh << 32) | information.FileIndexLow;
        return "fs:" + information.VolumeSerial.ToString("x") + ":" + index.ToString("x");
    }
    public static string VolumeSerial(SafeFileHandle handle) {
        return Information(handle).VolumeSerial.ToString("x");
    }
    public static string FinalPath(SafeFileHandle handle) {
        StringBuilder buffer = new StringBuilder(32768);
        uint length = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Capacity, 0);
        if (length == 0 || length >= buffer.Capacity)
            throw new Win32Exception(Marshal.GetLastWin32Error());
        string value = buffer.ToString();
        return value.StartsWith(@"\\?\", StringComparison.Ordinal) ? value.Substring(4) : value;
    }
    private static SafeFileHandle Duplicate(SafeFileHandle handle) {
        SafeFileHandle duplicate; IntPtr process = GetCurrentProcess();
        if (!DuplicateHandle(process, handle, process, out duplicate, 0, false, DUPLICATE_SAME_ACCESS))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return duplicate;
    }
    public static HerizonUndoFact Describe(SafeFileHandle handle) {
        BY_HANDLE_FILE_INFORMATION information = Information(handle);
        if ((information.Attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0)
            throw new InvalidOperationException("reparse point refused");
        string digest;
        using (SafeFileHandle duplicate = Duplicate(handle))
        using (FileStream stream = new FileStream(duplicate, FileAccess.Read, 65536, false))
        using (SHA256 sha = SHA256.Create()) {
            stream.Position = 0;
            digest = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
        }
        ulong fileTime = ((ulong)information.LastWriteTime.High << 32) | information.LastWriteTime.Low;
        decimal unixNs = ((decimal)fileTime - WINDOWS_TO_UNIX_100NS) * 100m;
        long size = ((long)information.FileSizeHigh << 32) | information.FileSizeLow;
        return new HerizonUndoFact {
            sha256 = digest, bytes = size,
            mtime_ns = Decimal.Truncate(unixNs).ToString(System.Globalization.CultureInfo.InvariantCulture),
            file_identity = Identity(handle)
        };
    }
    public static void CopyExact(SafeFileHandle source, SafeFileHandle destination, long maximum) {
        using (SafeFileHandle sourceCopy = Duplicate(source))
        using (SafeFileHandle destinationCopy = Duplicate(destination))
        using (FileStream input = new FileStream(sourceCopy, FileAccess.Read, 65536, false))
        using (FileStream output = new FileStream(destinationCopy, FileAccess.ReadWrite, 65536, false)) {
            if (input.Length > maximum) throw new InvalidOperationException("source exceeds 1 MiB");
            input.Position = 0; output.Position = 0; output.SetLength(0);
            byte[] buffer = new byte[65536]; long total = 0; int count;
            while ((count = input.Read(buffer, 0, buffer.Length)) > 0) {
                total += count;
                if (total > maximum) throw new InvalidOperationException("source exceeds 1 MiB");
                output.Write(buffer, 0, count);
            }
            output.Flush(true);
        }
    }
    public static void WriteExact(SafeFileHandle destination, byte[] content, long maximum) {
        if (content == null || content.LongLength > maximum)
            throw new InvalidOperationException("edit content exceeds bound");
        using (SafeFileHandle destinationCopy = Duplicate(destination))
        using (FileStream output = new FileStream(destinationCopy, FileAccess.ReadWrite, 65536, false)) {
            output.Position = 0; output.SetLength(0);
            output.Write(content, 0, content.Length);
            output.Flush(true);
        }
    }
    public static bool DestinationAbsent(SafeFileHandle parent, string leaf) {
        try { using (SafeFileHandle existing = OpenFile(parent, leaf, false)) { return false; } }
        catch (Win32Exception error) {
            if (error.NativeErrorCode == 2 || error.NativeErrorCode == 3) return true;
            throw new InvalidOperationException("source collision");
        }
    }
    public static void RenameRelative(
        SafeFileHandle source, SafeFileHandle destinationParent, string destinationLeaf) {
        ValidateLeaf(destinationLeaf);
        byte[] name = Encoding.Unicode.GetBytes(destinationLeaf);
        int rootOffset = IntPtr.Size;
        int lengthOffset = rootOffset + IntPtr.Size;
        int nameOffset = lengthOffset + 4;
        int bufferSize = nameOffset + name.Length + 2;
        IntPtr buffer = Marshal.AllocHGlobal(bufferSize);
        try {
            for (int index = 0; index < bufferSize; index++) Marshal.WriteByte(buffer, index, 0);
            Marshal.WriteIntPtr(buffer, rootOffset, destinationParent.DangerousGetHandle());
            Marshal.WriteInt32(buffer, lengthOffset, name.Length);
            Marshal.Copy(name, 0, new IntPtr(buffer.ToInt64() + nameOffset), name.Length);
            IO_STATUS_BLOCK ioStatus;
            int status = NtSetInformationFile(
                source, out ioStatus, buffer, (uint)bufferSize, FILE_RENAME_INFORMATION_CLASS);
            if (status < 0) {
                int code = (int)RtlNtStatusToDosError(status);
                if (code == 80 || code == 183) throw new InvalidOperationException("source collision");
                throw new Win32Exception(code);
            }
        } finally { Marshal.FreeHGlobal(buffer); }
    }
    public static void RenameRelativeReplacePosix(
        SafeFileHandle source, SafeFileHandle destinationParent, string destinationLeaf) {
        ValidateLeaf(destinationLeaf);
        byte[] name = Encoding.Unicode.GetBytes(destinationLeaf);
        int rootOffset = IntPtr.Size;
        int lengthOffset = rootOffset + IntPtr.Size;
        int nameOffset = lengthOffset + 4;
        int bufferSize = nameOffset + name.Length + 2;
        IntPtr buffer = Marshal.AllocHGlobal(bufferSize);
        try {
            for (int index = 0; index < bufferSize; index++) Marshal.WriteByte(buffer, index, 0);
            Marshal.WriteInt32(buffer, 0, unchecked((int)(FILE_RENAME_FLAG_REPLACE_IF_EXISTS | FILE_RENAME_FLAG_POSIX_SEMANTICS)));
            Marshal.WriteIntPtr(buffer, rootOffset, destinationParent.DangerousGetHandle());
            Marshal.WriteInt32(buffer, lengthOffset, name.Length);
            Marshal.Copy(name, 0, new IntPtr(buffer.ToInt64() + nameOffset), name.Length);
            IO_STATUS_BLOCK ioStatus;
            int status = NtSetInformationFile(source, out ioStatus, buffer, (uint)bufferSize, FILE_RENAME_INFORMATION_EX_CLASS);
            if (status < 0) throw new Win32Exception((int)RtlNtStatusToDosError(status));
        } finally { Marshal.FreeHGlobal(buffer); }
    }
    public static void DeleteAndClose(SafeFileHandle handle) {
        IntPtr buffer = Marshal.AllocHGlobal(1);
        try {
            Marshal.WriteByte(buffer, 0, 1);
            if (!SetFileInformationByHandle(handle, FILE_DISPOSITION_INFO_CLASS, buffer, 1))
                throw new Win32Exception(Marshal.GetLastWin32Error());
        } finally { Marshal.FreeHGlobal(buffer); }
        handle.Dispose();
    }
    public static void ClearTransientAttributes(SafeFileHandle handle) {
        uint attributes = Information(handle).Attributes
            & ~(FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_TEMPORARY);
        if (attributes == 0) attributes = FILE_ATTRIBUTE_NORMAL;
        FILE_BASIC_INFO information = new FILE_BASIC_INFO();
        information.FileAttributes = attributes;
        int size = Marshal.SizeOf(typeof(FILE_BASIC_INFO));
        IntPtr buffer = Marshal.AllocHGlobal(size);
        try {
            Marshal.StructureToPtr(information, buffer, false);
            if (!SetFileInformationByHandle(handle, FILE_BASIC_INFO_CLASS, buffer, (uint)size))
                throw new Win32Exception(Marshal.GetLastWin32Error());
        } finally { Marshal.FreeHGlobal(buffer); }
    }
    public static string ReadBoundedLine(int maximum) {
        StringBuilder value = new StringBuilder();
        while (true) {
            int next = Console.In.Read();
            if (next < 0) return value.Length == 0 ? null : value.ToString();
            if (next == 10) return value.ToString();
            if (next == 13) continue;
            if (value.Length >= maximum) throw new InvalidOperationException("control line too large");
            value.Append((char)next);
        }
    }
}
'@

function Assert-ExactKeys($value, [string[]] $expected, [string] $label) {
    if ($null -eq $value) { throw ($label + ' missing') }
    $actual = @($value.psobject.Properties.Name | Sort-Object)
    $wanted = @($expected | Sort-Object)
    if (($actual -join '|') -cne ($wanted -join '|')) { throw ($label + ' fields invalid') }
}
function Assert-Equal([string] $actual, [string] $expected, [string] $label) {
    if ($actual -cne $expected) { throw ($label + ' mismatch') }
}
function Assert-FinalPath([string] $actual, [string] $expected) {
    $left = [IO.Path]::GetFullPath($actual).TrimEnd('\')
    $right = [IO.Path]::GetFullPath($expected).TrimEnd('\')
    if (-not [string]::Equals($left, $right, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'final path mismatch'
    }
}
function Same-Fact($actual, $expected) {
    if ($null -eq $actual -or $null -eq $expected) { return $null -eq $actual -and $null -eq $expected }
    foreach ($field in @('sha256','bytes','mtime_ns','file_identity')) {
        if ([string] $actual.$field -cne [string] $expected.$field) { return $false }
    }
    return $true
}
function Leaf([string] $reference) {
    $parts = @($reference -split '/')
    return [string] $parts[$parts.Count - 1]
}
function Open-Root($root, $leases) {
    Assert-ExactKeys $root @('root_id','root_path','root_binding_digest','file_identity') 'root'
    $handle = [HerizonNativeFileUndo]::OpenRoot([string] $root.root_path)
    try {
        if ([HerizonNativeFileUndo]::IsReparse($handle)) { throw 'reparse point refused' }
        Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($handle)) ([string] $root.root_path)
        Assert-Equal ([HerizonNativeFileUndo]::Identity($handle)) ([string] $root.file_identity) 'root identity'
        $leases.Add($handle); return $handle
    } catch { $handle.Dispose(); throw }
}
function Open-Parents($rootHandle, $components, $leases) {
    $parent = $rootHandle
    foreach ($component in @($components)) {
        Assert-ExactKeys $component @('document_ref','kind','file_identity') 'parent component'
        if ([string] $component.kind -cne 'directory') { throw 'parent component kind invalid' }
        $handle = [HerizonNativeFileUndo]::OpenDirectory($parent, (Leaf ([string] $component.document_ref)))
        try {
            if ([HerizonNativeFileUndo]::IsReparse($handle)) { throw 'reparse point refused' }
            Assert-Equal ([HerizonNativeFileUndo]::Identity($handle)) ([string] $component.file_identity) 'component identity'
            $leases.Add($handle); $parent = $handle
        } catch { $handle.Dispose(); throw }
    }
    return $parent
}
function Open-Leaf($parent, [string] $leaf, [bool] $deleteAccess, $leases) {
    $handle = [HerizonNativeFileUndo]::TryOpenFile($parent, $leaf, $deleteAccess)
    if ($null -ne $handle) {
        if ([HerizonNativeFileUndo]::IsReparse($handle)) { $handle.Dispose(); throw 'reparse point refused' }
        $leases.Add($handle)
    }
    return $handle
}
function Fact-Or-Null($handle) {
    if ($null -eq $handle -or $handle.IsClosed) { return $null }
    return [HerizonNativeFileUndo]::Describe($handle)
}
function Write-Protocol([string] $prefix, $value) {
    [Console]::Out.WriteLine($prefix + ($value | ConvertTo-Json -Compress -Depth 8))
    [Console]::Out.Flush()
}
function Read-EditBytes($query, [string] $helperSessionId, [int] $ordinal) {
    $headerLine = [HerizonNativeFileUndo]::ReadBoundedLine(65536)
    if ($null -eq $headerLine) { throw 'edit restore header missing' }
    $header = $headerLine | ConvertFrom-Json
    Assert-ExactKeys $header @('schema_version','helper_session_id','undo_digest','ordinal','bytes','sha256','chunks') 'edit restore header'
    if (
        [string] $header.schema_version -cne 'herizon.files.undo-edit-content/v1' -or
        [string] $header.helper_session_id -cne $helperSessionId -or
        [string] $header.undo_digest -cne [string] $query.undo_digest -or
        [int] $header.ordinal -ne $ordinal -or
        [long] $header.bytes -ne [long] $query.original_source.bytes -or
        [string] $header.sha256 -cne [string] $query.original_source.sha256 -or
        [int] $header.chunks -lt 1 -or [int] $header.chunks -gt 21
    ) { throw 'edit restore header invalid' }
    $stream = [IO.MemoryStream]::new()
    try {
        for ($index = 0; $index -lt [int] $header.chunks; $index++) {
            $chunkLine = [HerizonNativeFileUndo]::ReadBoundedLine(65536)
            if ($null -eq $chunkLine) { throw 'edit restore chunk missing' }
            $chunk = $chunkLine | ConvertFrom-Json
            Assert-ExactKeys $chunk @('schema_version','helper_session_id','undo_digest','ordinal','index','content_base64') 'edit restore chunk'
            if (
                [string] $chunk.schema_version -cne 'herizon.files.undo-edit-chunk/v1' -or
                [string] $chunk.helper_session_id -cne $helperSessionId -or
                [string] $chunk.undo_digest -cne [string] $query.undo_digest -or
                [int] $chunk.ordinal -ne $ordinal -or [int] $chunk.index -ne $index -or
                -not ($chunk.content_base64 -is [string])
            ) { throw 'edit restore chunk lineage invalid' }
            $bytes = [Convert]::FromBase64String([string] $chunk.content_base64)
            if ($bytes.Length -gt 49152 -or [Convert]::ToBase64String($bytes) -cne [string] $chunk.content_base64) {
                throw 'edit restore chunk encoding invalid'
            }
            $stream.Write($bytes, 0, $bytes.Length)
            if ($stream.Length -gt 1000000 -or $stream.Length -gt [long] $header.bytes) { throw 'edit restore content exceeds bound' }
        }
        $content = $stream.ToArray()
        if ($content.Length -ne [long] $header.bytes) { throw 'edit restore content length mismatch' }
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $actual = ([BitConverter]::ToString($sha.ComputeHash($content))).Replace('-','').ToLowerInvariant() }
        finally { $sha.Dispose() }
        if ($actual -cne [string] $header.sha256) { throw 'edit restore content digest mismatch' }
        return $content
    } finally { $stream.Dispose() }
}

$helperSessionId = [Guid]::NewGuid().ToString('N')
$undoDigest = ''
$transactionId = ''
$leases = [Collections.Generic.List[IDisposable]]::new()
$completed = $false
$errorResult = $null
$mayHaveMutated = $false
$stage = $null
$sourceParked = $false
$published = $false
$backupName = $null
$stageName = $null
$backupHandle = $null
$quarantineName = $null
$destinationQuarantined = $false
$destinationRestored = $false
try {
    $queryText = [Text.Encoding]::UTF8.GetString(
        [Convert]::FromBase64String([string] $env:HERIZON_FILE_UNDO_QUERY_B64))
    if ([Text.Encoding]::UTF8.GetByteCount($queryText) -gt 20000) { throw 'query too large' }
    $query = $queryText | ConvertFrom-Json
    Assert-ExactKeys $query @(
        'schema_version','undo_id','transaction_id','undo_digest','operation','expires_at',
        'source_path','destination_path','source_leaf','destination_leaf','destination_policy','destination_precondition',
        'source_root','destination_root','source_parent_components','destination_parent_components',
        'original_source','applied_source','applied_destination','move_mode'
    ) 'query'
    if ([string] $query.schema_version -cne 'herizon.files.undo-helper-query/v1') { throw 'query version invalid' }
    $undoDigest = [string] $query.undo_digest
    $transactionId = [string] $query.transaction_id
    if ([string] $query.operation -ceq 'edit') {
        $hash = [Security.Cryptography.SHA256]::Create()
        try {
            $artifactToken = ([BitConverter]::ToString(
                $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes([string] $query.undo_id))
            )).Replace('-','').ToLowerInvariant().Substring(0,32)
        } finally { $hash.Dispose() }
        $stageName = '.herizon-undo-stage-' + $artifactToken + '.tmp'
        $backupName = '.herizon-undo-backup-' + $artifactToken + '.tmp'
    } elseif ([string] $query.destination_policy -ceq 'replace') {
        Assert-ExactKeys $query.destination_precondition @('sha256','bytes','mtime_ns','file_identity') 'destination precondition'
        $hash = [Security.Cryptography.SHA256]::Create()
        try {
            $transactionToken = ([BitConverter]::ToString(
                $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($transactionId))
            )).Replace('-','').ToLowerInvariant().Substring(0,32)
            $undoToken = ([BitConverter]::ToString(
                $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes([string] $query.undo_id))
            )).Replace('-','').ToLowerInvariant().Substring(0,32)
        } finally { $hash.Dispose() }
        $backupName = '.herizon-replace-backup-' + $transactionToken + '.tmp'
        $quarantineName = '.herizon-replace-undo-' + $undoToken + '.tmp'
    }
    $sourceRoot = Open-Root $query.source_root $leases
    $destinationRoot = if ([string] $query.destination_root.root_id -ceq [string] $query.source_root.root_id) {
        Assert-Equal ([string] $query.destination_root.root_path) ([string] $query.source_root.root_path) 'shared root path'
        Assert-Equal ([string] $query.destination_root.file_identity) ([string] $query.source_root.file_identity) 'shared root identity'
        $sourceRoot
    } else { Open-Root $query.destination_root $leases }
    if ([string] $query.operation -ceq 'move') {
        $actualMoveMode = if (
            [HerizonNativeFileUndo]::VolumeSerial($sourceRoot) -ceq
            [HerizonNativeFileUndo]::VolumeSerial($destinationRoot)
        ) { 'atomic' } else { 'saga' }
        if ([string] $query.move_mode -cne $actualMoveMode) { throw 'move mode mismatch' }
    } elseif ($null -ne $query.move_mode) { throw 'move mode invalid' }
    $sourceParent = Open-Parents $sourceRoot @($query.source_parent_components) $leases
    $destinationParent = Open-Parents $destinationRoot @($query.destination_parent_components) $leases
    Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($sourceParent)) ([IO.Path]::GetDirectoryName([string] $query.source_path))
    Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($destinationParent)) ([IO.Path]::GetDirectoryName([string] $query.destination_path))
    $sourceHandle = Open-Leaf $sourceParent ([string] $query.source_leaf) ([string] $query.operation -ceq 'edit') $leases
    $destinationHandle = if ([string] $query.operation -ceq 'edit') { $null } else {
        Open-Leaf $destinationParent ([string] $query.destination_leaf) $true $leases
    }
    if ($null -ne $sourceHandle) { Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($sourceHandle)) ([string] $query.source_path) }
    if ($null -ne $destinationHandle) { Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($destinationHandle)) ([string] $query.destination_path) }
    if ([string] $query.destination_policy -ceq 'replace') {
        $backupHandle = Open-Leaf $destinationParent $backupName $true $leases
        if ($null -ne $backupHandle) {
            $backupPath = [IO.Path]::Combine(
                [HerizonNativeFileUndo]::FinalPath($destinationParent), $backupName)
            Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($backupHandle)) $backupPath
        }
        if (-not [HerizonNativeFileUndo]::DestinationAbsent($destinationParent, $quarantineName)) {
            throw 'undo quarantine collision'
        }
    } elseif ([string] $query.operation -cne 'edit' -and [string] $query.destination_policy -cne 'refuse') {
        throw 'destination policy invalid'
    }
    $nativeSteps = if ([string] $query.operation -ceq 'edit') {
        if (-not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, $stageName) -or
            -not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, $backupName)) {
            throw 'undo artifact collision'
        }
        @(
            'validate_owned_postimage','stage_checkpoint_restore','park_edit_postimage',
            'publish_checkpoint_restore','remove_undo_backup'
        )
    } elseif ([string] $query.operation -ceq 'copy') {
        if ([string] $query.destination_policy -ceq 'replace') {
            @('validate_owned_postimage','park_owned_destination','restore_destination','remove_undo_quarantine')
        } else { @('validate_owned_postimage','remove_destination') }
    } elseif ([string] $query.operation -ceq 'rename') {
        if ([string] $query.destination_policy -ceq 'replace') {
            @('validate_owned_postimage','restore_source','restore_destination')
        } else { @('validate_owned_postimage','restore_source') }
    } elseif ([string] $query.operation -ceq 'move') {
        if ([string] $query.move_mode -ceq 'atomic') {
            if ([string] $query.destination_policy -ceq 'replace') {
                @('validate_owned_postimage','restore_source','restore_destination')
            } else { @('validate_owned_postimage','restore_source') }
        } else {
            if ([string] $query.destination_policy -ceq 'replace') {
                @(
                    'validate_owned_postimage','stage_source_restore','publish_source_restore',
                    'park_owned_destination','restore_destination','remove_undo_quarantine'
                )
            } else {
                @('validate_owned_postimage','stage_source_restore','publish_source_restore','remove_owned_destination')
            }
        }
    } else { throw 'operation invalid' }
    Write-Protocol 'HERIZON_FILE_UNDO_READY ' ([ordered]@{
        schema_version = 'herizon.files.undo-helper-ready/v1'; helper_session_id = $helperSessionId
        undo_digest = $undoDigest; transaction_id = $transactionId; operation = [string] $query.operation
    })
    $aborted = $false
    for ($ordinal = 0; $ordinal -lt $nativeSteps.Count; $ordinal++) {
        $line = [HerizonNativeFileUndo]::ReadBoundedLine(8192)
        if ($null -eq $line) { throw 'control stream closed' }
        $control = $line | ConvertFrom-Json
        if ([string] $control.schema_version -ceq 'herizon.files.undo-helper-abort/v1') {
            Assert-ExactKeys $control @('schema_version','helper_session_id','undo_digest') 'abort control'
            if ([string] $control.helper_session_id -cne $helperSessionId -or [string] $control.undo_digest -cne $undoDigest) {
                throw 'abort control lineage invalid'
            }
            $aborted = $true; break
        }
        Assert-ExactKeys $control @('schema_version','helper_session_id','undo_digest','ordinal','step_kind') 'step control'
        if (
            [string] $control.schema_version -cne 'herizon.files.undo-helper-step/v1' -or
            [string] $control.helper_session_id -cne $helperSessionId -or
            [string] $control.undo_digest -cne $undoDigest -or
            [int] $control.ordinal -ne $ordinal -or
            [string] $control.step_kind -cne [string] $nativeSteps[$ordinal]
        ) { throw 'step control lineage invalid' }
        $expires = [datetime]::ParseExact(
            [string] $query.expires_at, 'yyyy-MM-ddTHH:mm:ss.fffZ',
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::AssumeUniversal).ToUniversalTime()
        if ([datetime]::UtcNow -gt $expires) { throw 'undo grant expired' }
        $stepKind = [string] $nativeSteps[$ordinal]
        if ($stepKind -ceq 'validate_owned_postimage') {
            if ([string] $query.operation -ceq 'rename' -and $null -eq $sourceHandle) {
                $sourceHandle = Open-Leaf $sourceParent ([string] $query.source_leaf) $false $leases
            }
            $sourceFact = Fact-Or-Null $sourceHandle
            $destinationFact = Fact-Or-Null $destinationHandle
            $backupFact = Fact-Or-Null $backupHandle
            $owned = (Same-Fact $destinationFact $query.applied_destination) -and
                ([string] $query.operation -ceq 'copy' -or
                 (Same-Fact $sourceFact $query.applied_source)) -and
                ([string] $query.destination_policy -cne 'replace' -or
                 (Same-Fact $backupFact $query.destination_precondition))
            $verification = if ($owned) { 'CONFIRMED' } else { 'CONFLICT' }
            $evidence = if ([string] $query.operation -ceq 'edit') {
                [ordered]@{ source = $sourceFact; staged = $null; backup = $null }
            } elseif ([string] $query.destination_policy -ceq 'replace') {
                [ordered]@{
                    source = $sourceFact; destination = $destinationFact
                    backup = $backupFact; quarantine = $null
                }
            } else { [ordered]@{ source = $sourceFact; destination = $destinationFact } }
        } elseif ($stepKind -ceq 'stage_checkpoint_restore') {
            if ($null -eq $sourceHandle -or -not (Same-Fact (Fact-Or-Null $sourceHandle) $query.applied_source)) {
                throw 'owned edit postimage changed before mutation'
            }
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, $stageName) -or
                -not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, $backupName)) {
                throw 'undo artifact collision'
            }
            $currentFact = [HerizonNativeFileUndo]::Describe($sourceHandle)
            $mayHaveMutated = $true
            $stage = [HerizonNativeFileUndo]::CloneMetadataStage(
                [string] $query.source_path, $sourceParent, $stageName)
            $leases.Add($stage)
            $content = Read-EditBytes $query $helperSessionId $ordinal
            [HerizonNativeFileUndo]::WriteExact($stage, $content, 1000000)
            $stageFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $stageFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $stageFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'restored edit content mismatch'
            }
            $evidence = [ordered]@{
                source = $currentFact; staged = $stageFact; backup = $null
            }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'park_edit_postimage') {
            if ($null -eq $sourceHandle -or $null -eq $stage -or $sourceParked -or $published -or
                -not (Same-Fact (Fact-Or-Null $sourceHandle) $query.applied_source)) {
                throw 'owned edit postimage changed before park'
            }
            $stageFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $stageFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $stageFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'staged restore changed before park'
            }
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, $backupName)) {
                throw 'undo artifact collision'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::RenameRelative($sourceHandle, $sourceParent, $backupName)
            $sourceParked = $true
            $backupPath = [IO.Path]::Combine(
                [HerizonNativeFileUndo]::FinalPath($sourceParent), $backupName)
            Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($sourceHandle)) $backupPath
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, [string] $query.source_leaf)) {
                throw 'parked edit source name is not absent'
            }
            $backupFact = [HerizonNativeFileUndo]::Describe($sourceHandle)
            if (-not (Same-Fact $backupFact $query.applied_source)) {
                throw 'parked edit postimage mismatch'
            }
            $evidence = [ordered]@{ source = $null; staged = $stageFact; backup = $backupFact }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'publish_checkpoint_restore') {
            if ($null -eq $sourceHandle -or $null -eq $stage -or -not $sourceParked -or $published) {
                throw 'undo park state invalid'
            }
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, [string] $query.source_leaf)) {
                throw 'undo publish collision'
            }
            $stageFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $stageFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $stageFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'staged restore changed before publish'
            }
            $backupFact = [HerizonNativeFileUndo]::Describe($sourceHandle)
            if (-not (Same-Fact $backupFact $query.applied_source)) {
                throw 'parked edit postimage changed before publish'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::RenameRelative($stage, $sourceParent, [string] $query.source_leaf)
            $published = $true
            Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($stage)) ([string] $query.source_path)
            $sourceFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $sourceFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $sourceFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'restored edit content mismatch'
            }
            $evidence = [ordered]@{ source = $sourceFact; staged = $null; backup = $backupFact }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'remove_undo_backup') {
            if (-not $published -or $null -eq $stage -or $null -eq $sourceHandle) {
                throw 'undo publish state invalid'
            }
            $sourceFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $sourceFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $sourceFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'restored edit changed before backup removal'
            }
            $backupFact = [HerizonNativeFileUndo]::Describe($sourceHandle)
            if (-not (Same-Fact $backupFact $query.applied_source)) {
                throw 'undo backup changed before removal'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::DeleteAndClose($sourceHandle)
            [void] $leases.Remove($sourceHandle)
            $sourceHandle = $null
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, $backupName)) {
                throw 'undo backup removal was not observed'
            }
            $evidence = [ordered]@{ source = $sourceFact; staged = $null; backup = $null }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'remove_destination') {
            if ($null -eq $destinationHandle -or
                -not (Same-Fact (Fact-Or-Null $destinationHandle) $query.applied_destination)) {
                throw 'owned postimage changed before mutation'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::DeleteAndClose($destinationHandle)
            $sourceFact = Fact-Or-Null $sourceHandle
            $evidence = [ordered]@{ source = $sourceFact; destination = $null }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'restore_source') {
            if ($null -ne $sourceHandle -or $null -eq $destinationHandle -or
                -not (Same-Fact (Fact-Or-Null $destinationHandle) $query.applied_destination)) {
                throw 'owned postimage changed before mutation'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::RenameRelative($destinationHandle, $sourceParent, [string] $query.source_leaf)
            Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($destinationHandle)) ([string] $query.source_path)
            $sourceFact = Fact-Or-Null $destinationHandle
            if (-not (Same-Fact $sourceFact $query.original_source)) { throw 'restored source mismatch' }
            if ([string] $query.destination_policy -ceq 'replace') {
                $backupFact = Fact-Or-Null $backupHandle
                if (-not (Same-Fact $backupFact $query.destination_precondition)) {
                    throw 'replace backup changed before source restore'
                }
                $evidence = [ordered]@{
                    source = $sourceFact; destination = $null
                    backup = $backupFact; quarantine = $null
                }
            } else { $evidence = [ordered]@{ source = $sourceFact; destination = $null } }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'stage_source_restore') {
            if ($null -ne $sourceHandle -or $null -eq $destinationHandle -or
                -not (Same-Fact (Fact-Or-Null $destinationHandle) $query.applied_destination)) {
                throw 'owned postimage changed before staging'
            }
            $stageName = '.herizon-' + [Guid]::NewGuid().ToString('N') + '.tmp'
            $mayHaveMutated = $true
            $stage = [HerizonNativeFileUndo]::CreateStage($sourceParent, $stageName)
            $leases.Add($stage)
            [HerizonNativeFileUndo]::CopyExact($destinationHandle, $stage, 1048576)
            $stageFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $stageFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $stageFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'staged source content mismatch'
            }
            if ([string] $query.destination_policy -ceq 'replace') {
                $backupFact = Fact-Or-Null $backupHandle
                if (-not (Same-Fact $backupFact $query.destination_precondition)) {
                    throw 'replace backup changed before source staging'
                }
                $evidence = [ordered]@{
                    source = $null; destination = (Fact-Or-Null $destinationHandle)
                    staged = $stageFact; backup = $backupFact; quarantine = $null
                }
            } else {
                $evidence = [ordered]@{
                    source = $null; destination = (Fact-Or-Null $destinationHandle); staged = $stageFact
                }
            }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'publish_source_restore') {
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($sourceParent, [string] $query.source_leaf)) {
                throw 'source collision'
            }
            if ($null -eq $stage -or $published -or $null -eq $destinationHandle -or
                -not (Same-Fact (Fact-Or-Null $destinationHandle) $query.applied_destination)) {
                throw 'owned postimage changed before source publish'
            }
            [HerizonNativeFileUndo]::ClearTransientAttributes($stage)
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::RenameRelative($stage, $sourceParent, [string] $query.source_leaf)
            $published = $true
            Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($stage)) ([string] $query.source_path)
            $sourceFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $sourceFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $sourceFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'restored source content mismatch'
            }
            if ([string] $query.destination_policy -ceq 'replace') {
                $backupFact = Fact-Or-Null $backupHandle
                if (-not (Same-Fact $backupFact $query.destination_precondition)) {
                    throw 'replace backup changed before destination park'
                }
                $evidence = [ordered]@{
                    source = $sourceFact; destination = (Fact-Or-Null $destinationHandle)
                    backup = $backupFact; quarantine = $null
                }
            } else {
                $evidence = [ordered]@{
                    source = $sourceFact; destination = (Fact-Or-Null $destinationHandle)
                }
            }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'park_owned_destination') {
            if ($null -eq $destinationHandle -or $destinationQuarantined -or $destinationRestored -or
                -not (Same-Fact (Fact-Or-Null $destinationHandle) $query.applied_destination) -or
                -not (Same-Fact (Fact-Or-Null $backupHandle) $query.destination_precondition)) {
                throw 'owned replace destination changed before park'
            }
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($destinationParent, $quarantineName)) {
                throw 'undo quarantine collision'
            }
            $sourceFact = if ([string] $query.operation -ceq 'copy') {
                Fact-Or-Null $sourceHandle
            } else { [HerizonNativeFileUndo]::Describe($stage) }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::RenameRelative(
                $destinationHandle, $destinationParent, $quarantineName)
            $destinationQuarantined = $true
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($destinationParent, [string] $query.destination_leaf)) {
                throw 'parked owned destination name is not absent'
            }
            $quarantineFact = [HerizonNativeFileUndo]::Describe($destinationHandle)
            if (-not (Same-Fact $quarantineFact $query.applied_destination)) {
                throw 'undo quarantine fact mismatch'
            }
            $evidence = [ordered]@{
                source = $sourceFact; destination = $null
                backup = (Fact-Or-Null $backupHandle); quarantine = $quarantineFact
            }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'restore_destination') {
            if ($null -eq $backupHandle -or $destinationRestored -or
                -not (Same-Fact (Fact-Or-Null $backupHandle) $query.destination_precondition) -or
                -not [HerizonNativeFileUndo]::DestinationAbsent($destinationParent, [string] $query.destination_leaf)) {
                throw 'replace backup changed before destination restore'
            }
            if ([string] $query.operation -ceq 'copy' -or [string] $query.move_mode -ceq 'saga') {
                if (-not $destinationQuarantined -or $null -eq $destinationHandle -or
                    -not (Same-Fact (Fact-Or-Null $destinationHandle) $query.applied_destination)) {
                    throw 'owned replace destination quarantine changed'
                }
            }
            $sourceFact = if ([string] $query.operation -ceq 'copy') {
                Fact-Or-Null $sourceHandle
            } elseif ([string] $query.move_mode -ceq 'saga') {
                [HerizonNativeFileUndo]::Describe($stage)
            } else { [HerizonNativeFileUndo]::Describe($destinationHandle) }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::RenameRelative(
                $backupHandle, $destinationParent, [string] $query.destination_leaf)
            $destinationRestored = $true
            Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($backupHandle)) ([string] $query.destination_path)
            $restoredDestination = [HerizonNativeFileUndo]::Describe($backupHandle)
            if (-not (Same-Fact $restoredDestination $query.destination_precondition)) {
                throw 'restored destination mismatch'
            }
            $quarantineFact = if ($destinationQuarantined) {
                [HerizonNativeFileUndo]::Describe($destinationHandle)
            } else { $null }
            $evidence = [ordered]@{
                source = $sourceFact; destination = $restoredDestination
                backup = $null; quarantine = $quarantineFact
            }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'remove_undo_quarantine') {
            if (-not $destinationRestored -or -not $destinationQuarantined -or
                $null -eq $destinationHandle -or
                -not (Same-Fact ([HerizonNativeFileUndo]::Describe($destinationHandle)) $query.applied_destination)) {
                throw 'undo quarantine changed before removal'
            }
            $sourceFact = if ([string] $query.operation -ceq 'copy') {
                Fact-Or-Null $sourceHandle
            } else { [HerizonNativeFileUndo]::Describe($stage) }
            $restoredDestination = [HerizonNativeFileUndo]::Describe($backupHandle)
            if (-not (Same-Fact $restoredDestination $query.destination_precondition)) {
                throw 'restored destination changed before quarantine removal'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::DeleteAndClose($destinationHandle)
            [void] $leases.Remove($destinationHandle)
            $destinationHandle = $null
            if (-not [HerizonNativeFileUndo]::DestinationAbsent($destinationParent, $quarantineName)) {
                throw 'undo quarantine removal was not observed'
            }
            $evidence = [ordered]@{
                source = $sourceFact; destination = $restoredDestination
                backup = $null; quarantine = $null
            }
            $verification = 'CONFIRMED'
        } elseif ($stepKind -ceq 'remove_owned_destination') {
            if (-not $published -or $null -eq $stage -or $null -eq $destinationHandle -or
                -not (Same-Fact (Fact-Or-Null $destinationHandle) $query.applied_destination)) {
                throw 'owned destination changed before removal'
            }
            $sourceFact = [HerizonNativeFileUndo]::Describe($stage)
            if ([string] $sourceFact.sha256 -cne [string] $query.original_source.sha256 -or
                [string] $sourceFact.bytes -cne [string] $query.original_source.bytes) {
                throw 'restored source changed before destination removal'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileUndo]::DeleteAndClose($destinationHandle)
            [void] $leases.Remove($destinationHandle)
            $destinationHandle = $null
            $evidence = [ordered]@{ source = $sourceFact; destination = $null }
            $verification = 'CONFIRMED'
        } else {
            throw 'step kind invalid'
        }
        Write-Protocol 'HERIZON_FILE_UNDO_STEP ' ([ordered]@{
            schema_version = 'herizon.files.undo-helper-step-result/v1'; helper_session_id = $helperSessionId
            undo_digest = $undoDigest; transaction_id = $transactionId; ordinal = $ordinal
            step_kind = $stepKind; verification = $verification; evidence = $evidence
        })
        $mayHaveMutated = $false
    }
    if (-not $aborted) {
        $closeLine = [HerizonNativeFileUndo]::ReadBoundedLine(8192)
        if ($null -eq $closeLine) { throw 'control stream closed' }
        $close = $closeLine | ConvertFrom-Json
        Assert-ExactKeys $close @('schema_version','helper_session_id','undo_digest') 'close control'
        if (
            [string] $close.schema_version -cne 'herizon.files.undo-helper-close/v1' -or
            [string] $close.helper_session_id -cne $helperSessionId -or
            [string] $close.undo_digest -cne $undoDigest
        ) { throw 'close control lineage invalid' }
    }
    $completed = $true
} catch {
    $message = [string] $_.Exception.Message
    $nativeError = $_.Exception
    while ($null -ne $nativeError.InnerException) { $nativeError = $nativeError.InnerException }
    $errorCode = if ($message -match 'collision') { 'UNDO_COLLISION' }
        elseif ($message -match 'reparse point') { 'REPARSE_POINT_REFUSED' }
        elseif ($message -match 'identity|postimage|mismatch|changed') { 'OWNED_POSTIMAGE_CHANGED' }
        elseif ($message -match 'expired') { 'GRANT_EXPIRED' }
        elseif ($nativeError -is [ComponentModel.Win32Exception]) { 'NATIVE_WIN32_' + [string] $nativeError.NativeErrorCode }
        else { 'NATIVE_UNDO_REJECTED' }
    $errorResult = [ordered]@{
        schema_version = 'herizon.files.undo-helper-error/v1'; helper_session_id = $helperSessionId
        undo_digest = $undoDigest; transaction_id = $transactionId
        error_code = $errorCode; may_have_mutated = [bool] $mayHaveMutated
    }
} finally {
    $cleanupFailed = $false
    if ($destinationQuarantined -and -not $destinationRestored -and
        $null -ne $destinationHandle -and -not $destinationHandle.IsClosed) {
        try {
            if ([HerizonNativeFileUndo]::DestinationAbsent(
                $destinationParent, [string] $query.destination_leaf)) {
                [HerizonNativeFileUndo]::RenameRelative(
                    $destinationHandle, $destinationParent, [string] $query.destination_leaf)
                Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($destinationHandle)) ([string] $query.destination_path)
                if (-not (Same-Fact ([HerizonNativeFileUndo]::Describe($destinationHandle)) $query.applied_destination)) {
                    throw 'undo destination rollback mismatch'
                }
                $destinationQuarantined = $false
            } else {
                throw 'undo destination rollback collision'
            }
        } catch {
            $cleanupFailed = $true
            $mayHaveMutated = $true
        }
    }
    if ([string] $query.operation -ceq 'edit' -and $sourceParked -and -not $published -and
        $null -ne $sourceHandle -and -not $sourceHandle.IsClosed) {
        try {
            if ([HerizonNativeFileUndo]::DestinationAbsent($sourceParent, [string] $query.source_leaf)) {
                [HerizonNativeFileUndo]::RenameRelative(
                    $sourceHandle, $sourceParent, [string] $query.source_leaf)
                Assert-FinalPath ([HerizonNativeFileUndo]::FinalPath($sourceHandle)) ([string] $query.source_path)
                if (-not (Same-Fact ([HerizonNativeFileUndo]::Describe($sourceHandle)) $query.applied_source)) {
                    throw 'undo rollback postimage mismatch'
                }
                $sourceParked = $false
            } else {
                throw 'undo rollback collision'
            }
        } catch {
            $cleanupFailed = $true
            $mayHaveMutated = $true
        }
    }
    if ($null -ne $stage -and -not $published) {
        try {
            [HerizonNativeFileUndo]::DeleteAndClose($stage)
            [void] $leases.Remove($stage)
        } catch { $cleanupFailed = $true }
    }
    for ($index = $leases.Count - 1; $index -ge 0; $index--) {
        try { $leases[$index].Dispose() } catch { $cleanupFailed = $true }
    }
    if ($cleanupFailed) {
        $completed = $false
        $errorResult = [ordered]@{
            schema_version = 'herizon.files.undo-helper-error/v1'; helper_session_id = $helperSessionId
            undo_digest = $undoDigest; transaction_id = $transactionId
            error_code = 'NATIVE_CLEANUP_FAILED'; may_have_mutated = [bool] $mayHaveMutated
        }
    }
}
if ($completed) {
    Write-Protocol 'HERIZON_FILE_UNDO_CLOSED ' ([ordered]@{
        schema_version = 'herizon.files.undo-helper-closed/v1'
        helper_session_id = $helperSessionId; undo_digest = $undoDigest
    })
} elseif ($null -ne $errorResult) {
    Write-Protocol 'HERIZON_FILE_UNDO_ERROR ' $errorResult
}
`;
const FILE_UNDO_SCRIPT_GZIP_B64 = gzipSync(
  Buffer.from(FILE_UNDO_SCRIPT, "utf8"), { level: 9 }
).toString("base64");
const FILE_UNDO_LOADER = String.raw`$b=[Convert]::FromBase64String($env:HERIZON_FILE_UNDO_SCRIPT_GZIP_B64);$m=[IO.MemoryStream]::new($b);$g=[IO.Compression.GzipStream]::new($m,[IO.Compression.CompressionMode]::Decompress);$r=[IO.StreamReader]::new($g,[Text.Encoding]::UTF8);& ([scriptblock]::Create($r.ReadToEnd()))`;

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new FileTransactionContractError(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, keys: string[], label: string): void {
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) {
    throw new FileTransactionContractError(`${label} fields are invalid`);
  }
}

function fact(value: unknown, label: string): FileFact {
  const item = object(value, label);
  exactKeys(item, ["sha256", "bytes", "mtime_ns", "file_identity"], label);
  if (
    typeof item.sha256 !== "string" || !DIGEST.test(item.sha256)
    || !Number.isSafeInteger(item.bytes) || (item.bytes as number) < 0
    || (item.bytes as number) > 1_048_576
    || typeof item.mtime_ns !== "string" || !UNSIGNED.test(item.mtime_ns)
    || typeof item.file_identity !== "string" || !FILE_IDENTITY.test(item.file_identity)
  ) throw new FileTransactionContractError(`${label} is invalid`);
  return {
    sha256: item.sha256,
    bytes: item.bytes as number,
    mtime_ns: item.mtime_ns,
    file_identity: item.file_identity
  };
}

function maybeFact(value: unknown, label: string): FileFact | null {
  return value === null ? null : fact(value, label);
}

function sameFact(left: FileFact | null, right: Readonly<FileFact> | null): boolean {
  return left === null || right === null
    ? left === right
    : left.sha256 === right.sha256 && left.bytes === right.bytes
      && left.mtime_ns === right.mtime_ns && left.file_identity === right.file_identity;
}

function sameContent(left: FileFact | null, right: Readonly<FileFact>): boolean {
  return left !== null && left.sha256 === right.sha256 && left.bytes === right.bytes;
}

function buildQuery(grant: FileUndoExecutionGrant): Record<string, unknown> {
  const destination = grant.request.destination;
  const isEdit = grant.request.operation === "edit";
  const sourceRoot = grant.roots.find((root) => root.root_id === grant.request.source.root_id)!;
  const destinationRoot = isEdit ? sourceRoot
    : grant.roots.find((root) => root.root_id === destination!.root_id)!;
  return {
    schema_version: "herizon.files.undo-helper-query/v1",
    undo_id: grant.undo.undo_id,
    transaction_id: grant.request.transaction_id,
    undo_digest: grant.undo_digest,
    operation: grant.request.operation,
    move_mode: grant.move_mode,
    destination_policy: isEdit ? null : destination!.policy,
    destination_precondition: isEdit || destination!.precondition.kind === "absent"
      ? null : destination!.precondition.file,
    expires_at: grant.expires_at,
    source_path: grant.source_path,
    destination_path: isEdit ? grant.source_path : grant.destination_path,
    source_leaf: grant.request.source.document_ref.split("/").at(-1),
    destination_leaf: (isEdit ? grant.request.source.document_ref : destination!.document_ref).split("/").at(-1),
    source_root: sourceRoot,
    destination_root: destinationRoot,
    source_parent_components: grant.source_parent_components,
    destination_parent_components: isEdit ? grant.source_parent_components : grant.destination_parent_components,
    original_source: grant.request.source.precondition,
    applied_source: grant.applied_receipt.source_postcondition,
    applied_destination: grant.applied_receipt.destination_postcondition
  };
}

function boundedEnvironment(query: Record<string, unknown>): NodeJS.ProcessEnv {
  const json = JSON.stringify(query);
  if (Buffer.byteLength(json, "utf8") > MAX_QUERY_BYTES) {
    throw new FileTransactionContractError("File undo helper query is too large");
  }
  const environment: NodeJS.ProcessEnv = {};
  for (const name of [
    "SystemDrive", "SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA", "ProgramData"
  ]) {
    const value = process.env[name];
    if (value) environment[name] = value;
  }
  environment.HERIZON_FILE_UNDO_QUERY_B64 = Buffer.from(json, "utf8").toString("base64");
  environment.HERIZON_FILE_UNDO_SCRIPT_GZIP_B64 = FILE_UNDO_SCRIPT_GZIP_B64;
  const environmentUnits = Object.entries(environment).reduce(
    (total, [name, value]) => total + name.length + (value?.length ?? 0) + 2,
    1
  );
  if (environmentUnits > 30_000) {
    throw new FileTransactionContractError("File undo helper query exceeds the Windows environment bound");
  }
  return environment;
}

type LineReader = { next(timeoutMs: number, label: string): Promise<string> };

function lineReader(child: ChildProcessWithoutNullStreams): LineReader {
  let buffer = "";
  const lines: string[] = [];
  const waiters: Array<{ resolve(value: string): void; reject(error: Error): void }> = [];
  let terminalError: Error | null = null;
  const fail = (error: Error) => {
    if (terminalError) return;
    terminalError = error;
    for (const waiter of waiters.splice(0)) waiter.reject(error);
  };
  child.stdout.on("data", (chunk: unknown) => {
    if (terminalError) return;
    buffer += Buffer.from(chunk as Uint8Array).toString("utf8");
    if (Buffer.byteLength(buffer, "utf8") > MAX_PROTOCOL_BYTES) {
      fail(new FileTransactionContractError("File undo helper output is too large"));
      return;
    }
    while (true) {
      const index = buffer.indexOf("\n");
      if (index < 0) break;
      const line = buffer.slice(0, index).replace(/\r$/, "");
      buffer = buffer.slice(index + 1);
      const waiter = waiters.shift();
      if (waiter) waiter.resolve(line); else lines.push(line);
      if (lines.length > 8) {
        lines.splice(0);
        fail(new FileTransactionContractError("File undo helper emitted too many messages"));
        return;
      }
    }
  });
  child.once("error", () => fail(new FileTransactionContractError("File undo helper failed")));
  child.once("close", () => fail(new FileTransactionContractError("File undo helper exited")));
  return {
    next(timeoutMs, label) {
      if (terminalError) return Promise.reject(terminalError);
      if (lines.length) return Promise.resolve(lines.shift()!);
      return new Promise<string>((resolve, reject) => {
        const waiter = {
          resolve: (value: string) => { clearTimeout(timer); resolve(value); },
          reject: (error: Error) => { clearTimeout(timer); reject(error); }
        };
        waiters.push(waiter);
        const timer = setTimeout(() => {
          const index = waiters.indexOf(waiter);
          if (index >= 0) waiters.splice(index, 1);
          reject(new FileTransactionContractError(`${label} timeout`));
        }, timeoutMs);
        timer.unref?.();
      });
    }
  };
}

function jsonAfterPrefix(
  line: string,
  prefix: string,
  label: string,
  grant: FileUndoExecutionGrant,
  helperSessionId?: string
): Record<string, unknown> {
  if (line.startsWith(ERROR_PREFIX)) {
    const error = object(JSON.parse(line.slice(ERROR_PREFIX.length)), "File undo helper error");
    exactKeys(error, [
      "schema_version", "helper_session_id", "undo_digest", "transaction_id",
      "error_code", "may_have_mutated"
    ], "File undo helper error");
    if (
      error.schema_version !== "herizon.files.undo-helper-error/v1"
      || typeof error.helper_session_id !== "string" || !HELPER_ID.test(error.helper_session_id)
      || (helperSessionId !== undefined && error.helper_session_id !== helperSessionId)
      || error.undo_digest !== grant.undo_digest
      || error.transaction_id !== grant.request.transaction_id
      || typeof error.error_code !== "string" || !/^[A-Z][A-Z0-9_]{2,63}$/.test(error.error_code)
      || typeof error.may_have_mutated !== "boolean"
    ) throw new FileTransactionContractError("File undo helper error evidence is invalid");
    throw new NativeFileUndoHelperError(
      `File undo helper rejected the operation: ${error.error_code}`,
      error.error_code,
      error.may_have_mutated
    );
  }
  if (!line.startsWith(prefix)) throw new FileTransactionContractError(`${label} prefix is invalid`);
  return object(JSON.parse(line.slice(prefix.length)), label);
}

function parseReady(line: string, grant: FileUndoExecutionGrant): string {
  const value = jsonAfterPrefix(line, READY_PREFIX, "File undo helper ready message", grant);
  exactKeys(value, [
    "schema_version", "helper_session_id", "undo_digest", "transaction_id", "operation"
  ], "File undo helper ready message");
  if (
    value.schema_version !== "herizon.files.undo-helper-ready/v1"
    || typeof value.helper_session_id !== "string" || !HELPER_ID.test(value.helper_session_id)
    || value.undo_digest !== grant.undo_digest
    || value.transaction_id !== grant.request.transaction_id
    || value.operation !== grant.request.operation
  ) throw new FileTransactionContractError("File undo helper ready lineage is invalid");
  return value.helper_session_id;
}

function parseStep(
  line: string,
  grant: FileUndoExecutionGrant,
  helperSessionId: string,
  ordinal: number,
  stepKind: NativeFileUndoStepKind
): NativeFileUndoStepResult {
  const value = jsonAfterPrefix(
    line, STEP_PREFIX, "File undo helper step message", grant, helperSessionId
  );
  exactKeys(value, [
    "schema_version", "helper_session_id", "undo_digest", "transaction_id",
    "ordinal", "step_kind", "verification", "evidence"
  ], "File undo helper step message");
  if (
    value.schema_version !== "herizon.files.undo-helper-step-result/v1"
    || value.helper_session_id !== helperSessionId
    || value.undo_digest !== grant.undo_digest
    || value.transaction_id !== grant.request.transaction_id
    || value.ordinal !== ordinal || value.step_kind !== stepKind
    || (value.verification !== "CONFIRMED" && value.verification !== "CONFLICT")
    || (stepKind !== "validate_owned_postimage" && value.verification !== "CONFIRMED")
  ) throw new FileTransactionContractError("File undo helper step lineage is invalid");
  const evidenceValue = object(value.evidence, "File undo helper step evidence");
  const editStep = grant.request.operation === "edit";
  const replace = !editStep && grant.request.destination?.policy === "replace";
  exactKeys(evidenceValue, editStep
    ? ["source", "staged", "backup"]
    : replace
      ? stepKind === "stage_source_restore"
        ? ["source", "destination", "staged", "backup", "quarantine"]
        : ["source", "destination", "backup", "quarantine"]
    : stepKind === "stage_source_restore"
      ? ["source", "destination", "staged"]
      : ["source", "destination"], "File undo helper step evidence");
  const evidence: FileUndoEvidence = {
    source: maybeFact(evidenceValue.source, "File undo helper source evidence")
  };
  if (editStep) {
    evidence.staged = maybeFact(evidenceValue.staged, "File undo helper staged evidence");
    evidence.backup = maybeFact(evidenceValue.backup, "File undo helper backup evidence");
  } else {
    evidence.destination = maybeFact(
      evidenceValue.destination, "File undo helper destination evidence"
    );
    if (stepKind === "stage_source_restore") {
      evidence.staged = fact(evidenceValue.staged, "File undo helper staged evidence");
    }
    if (replace) {
      evidence.backup = maybeFact(
        evidenceValue.backup, "File undo helper replace backup evidence"
      );
      evidence.quarantine = maybeFact(
        evidenceValue.quarantine, "File undo helper quarantine evidence"
      );
    }
  }
  if (stepKind === "validate_owned_postimage") {
    const destinationPreimage = grant.request.destination?.precondition.kind === "present"
      ? grant.request.destination.precondition.file : null;
    const matches = editStep
      ? sameFact(evidence.source, grant.applied_receipt.source_postcondition)
        && evidence.staged === null && evidence.backup === null
      : replace
        ? destinationPreimage !== null
          && sameFact(evidence.destination ?? null, grant.applied_receipt.destination_postcondition)
          && sameFact(evidence.backup ?? null, destinationPreimage)
          && evidence.quarantine === null
          && (grant.request.operation === "copy"
            || sameFact(evidence.source, grant.applied_receipt.source_postcondition))
      : sameFact(evidence.destination ?? null, grant.applied_receipt.destination_postcondition)
        && (grant.request.operation === "copy"
          || sameFact(evidence.source, grant.applied_receipt.source_postcondition));
    if ((value.verification === "CONFIRMED") !== matches) {
      throw new FileTransactionContractError("File undo helper ownership evidence is invalid");
    }
  } else if (replace) {
    const destinationPreimage = grant.request.destination?.precondition.kind === "present"
      ? grant.request.destination.precondition.file : null;
    if (destinationPreimage === null) {
      throw new FileTransactionContractError("File undo replace preimage is invalid");
    }
    const backupMatches = sameFact(evidence.backup ?? null, destinationPreimage);
    const ownedDestination = sameFact(
      evidence.destination ?? null, grant.applied_receipt.destination_postcondition
    );
    const quarantineMatches = sameFact(
      evidence.quarantine ?? null, grant.applied_receipt.destination_postcondition
    );
    const copySource = grant.request.operation === "copy";
    const sagaMove = grant.request.operation === "move" && grant.move_mode === "saga";
    if (stepKind === "stage_source_restore") {
      if (!sagaMove || evidence.source !== null || !ownedDestination
        || !sameContent(evidence.staged ?? null, grant.request.source.precondition)
        || !backupMatches || evidence.quarantine !== null) {
        throw new FileTransactionContractError("File undo replace staged evidence is invalid");
      }
    } else if (stepKind === "publish_source_restore") {
      if (!sagaMove || !sameContent(evidence.source, grant.request.source.precondition)
        || !ownedDestination || !backupMatches || evidence.quarantine !== null) {
        throw new FileTransactionContractError("File undo replace published evidence is invalid");
      }
    } else if (stepKind === "restore_source") {
      if (copySource || sagaMove
        || !sameFact(evidence.source, grant.request.source.precondition)
        || evidence.destination !== null || !backupMatches || evidence.quarantine !== null) {
        throw new FileTransactionContractError("File undo replace source evidence is invalid");
      }
    } else if (stepKind === "park_owned_destination") {
      if (evidence.destination !== null || !backupMatches || !quarantineMatches
        || (copySource ? evidence.source === null
          : !sameContent(evidence.source, grant.request.source.precondition))) {
        throw new FileTransactionContractError("File undo replace park evidence is invalid");
      }
    } else if (stepKind === "restore_destination") {
      if (!sameFact(evidence.destination ?? null, destinationPreimage)
        || evidence.backup !== null
        || (copySource || sagaMove ? !quarantineMatches : evidence.quarantine !== null)
        || (copySource ? evidence.source === null
          : sagaMove ? !sameContent(evidence.source, grant.request.source.precondition)
            : !sameFact(evidence.source, grant.request.source.precondition))) {
        throw new FileTransactionContractError("File undo replace destination evidence is invalid");
      }
    } else if (stepKind === "remove_undo_quarantine") {
      if (!sameFact(evidence.destination ?? null, destinationPreimage)
        || evidence.backup !== null || evidence.quarantine !== null
        || (copySource ? evidence.source === null
          : !sameContent(evidence.source, grant.request.source.precondition))) {
        throw new FileTransactionContractError("File undo replace cleanup evidence is invalid");
      }
    } else {
      throw new FileTransactionContractError("File undo replace step is invalid");
    }
  } else if (stepKind === "stage_source_restore") {
    if (
      evidence.source !== null
      || !sameFact(evidence.destination ?? null, grant.applied_receipt.destination_postcondition)
      || !sameContent(evidence.staged ?? null, grant.request.source.precondition)
    ) throw new FileTransactionContractError("File undo helper staged evidence is invalid");
  } else if (stepKind === "publish_source_restore") {
    if (
      !sameContent(evidence.source, grant.request.source.precondition)
      || !sameFact(evidence.destination ?? null, grant.applied_receipt.destination_postcondition)
    ) throw new FileTransactionContractError("File undo helper published evidence is invalid");
  } else if (stepKind === "remove_owned_destination") {
    if (!sameContent(evidence.source, grant.request.source.precondition)
      || evidence.destination !== null) {
      throw new FileTransactionContractError("File undo helper move removal evidence is invalid");
    }
  } else if (stepKind === "remove_destination" && grant.request.operation === "copy") {
    if (evidence.destination !== null) {
      throw new FileTransactionContractError("File undo helper copy removal evidence is invalid");
    }
  } else if (stepKind === "stage_checkpoint_restore") {
    if (!sameFact(evidence.source, grant.applied_receipt.source_postcondition)
      || !sameContent(evidence.staged ?? null, grant.request.source.precondition)
      || evidence.backup !== null) {
      throw new FileTransactionContractError("File undo helper edit stage evidence is invalid");
    }
  } else if (stepKind === "park_edit_postimage") {
    if (evidence.source !== null
      || !sameContent(evidence.staged ?? null, grant.request.source.precondition)
      || !sameFact(evidence.backup ?? null, grant.applied_receipt.source_postcondition)) {
      throw new FileTransactionContractError("File undo helper edit park evidence is invalid");
    }
  } else if (stepKind === "publish_checkpoint_restore") {
    if (!sameContent(evidence.source, grant.request.source.precondition)
      || evidence.staged !== null
      || !sameFact(evidence.backup ?? null, grant.applied_receipt.source_postcondition)) {
      throw new FileTransactionContractError("File undo helper edit publish evidence is invalid");
    }
  } else if (stepKind === "remove_undo_backup") {
    if (!sameContent(evidence.source, grant.request.source.precondition)
      || evidence.staged !== null || evidence.backup !== null) {
      throw new FileTransactionContractError("File undo helper edit cleanup evidence is invalid");
    }
  } else if (!sameFact(evidence.source, grant.request.source.precondition)
    || evidence.destination !== null) {
    throw new FileTransactionContractError("File undo helper restored evidence is invalid");
  }
  return {
    ordinal,
    stepKind,
    verification: value.verification,
    evidence
  };
}

export async function startWindowsFileUndoHelper(
  grant: FileUndoExecutionGrant,
  options: {
    spawn?: SpawnAdapter;
    readyTimeoutMs?: number;
    stepTimeoutMs?: number;
    closeTimeoutMs?: number;
  } = {}
): Promise<WindowsFileUndoHelperSession> {
  const spawn = options.spawn ?? (nodeSpawn as SpawnAdapter);
  const powershellPath = `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`;
  const environment = boundedEnvironment(buildQuery(grant));
  let child: ChildProcessWithoutNullStreams;
  try {
    child = spawn(powershellPath, [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", FILE_UNDO_LOADER
    ], {
      shell: false,
      windowsVerbatimArguments: false,
      windowsHide: true,
      detached: false,
      cwd: process.env.SystemRoot ?? "C:\\Windows",
      env: environment,
      stdio: ["pipe", "pipe", "pipe"]
    });
  } catch {
    throw new FileTransactionContractError("File undo helper could not start");
  }
  const reader = lineReader(child);
  let stderr = "";
  child.stderr.on("data", (chunk: unknown) => {
    stderr += Buffer.from(chunk as Uint8Array).toString("utf8");
    if (Buffer.byteLength(stderr, "utf8") > MAX_PROTOCOL_BYTES) child.kill();
  });
  let helperSessionId: string;
  try {
    helperSessionId = parseReady(
      await reader.next(options.readyTimeoutMs ?? 15_000, "File undo helper readiness"),
      grant
    );
  } catch (error) {
    child.stdin.end(); child.kill();
    throw error;
  }
  const expected = grant.request.operation === "edit"
    ? [
        "validate_owned_postimage", "stage_checkpoint_restore", "park_edit_postimage",
        "publish_checkpoint_restore", "remove_undo_backup"
      ] as const
    : grant.request.operation === "copy"
    ? grant.request.destination?.policy === "replace"
      ? [
          "validate_owned_postimage", "park_owned_destination",
          "restore_destination", "remove_undo_quarantine"
        ] as const
      : ["validate_owned_postimage", "remove_destination"] as const
    : grant.request.operation === "move" && grant.move_mode === "saga"
      ? grant.request.destination?.policy === "replace"
        ? [
            "validate_owned_postimage", "stage_source_restore", "publish_source_restore",
            "park_owned_destination", "restore_destination", "remove_undo_quarantine"
          ] as const
        : [
            "validate_owned_postimage", "stage_source_restore",
            "publish_source_restore", "remove_owned_destination"
          ] as const
      : grant.request.destination?.policy === "replace"
        ? ["validate_owned_postimage", "restore_source", "restore_destination"] as const
        : ["validate_owned_postimage", "restore_source"] as const;
  let nextOrdinal = 0;
  let closed = false;
  return {
    helperSessionId,
    async runStep(ordinal, stepKind, contentBytes) {
      if (closed) throw new FileTransactionContractError("File undo helper is closed");
      if (ordinal !== nextOrdinal || expected[ordinal] !== stepKind) {
        throw new FileTransactionContractError("File undo helper step order is invalid");
      }
      const control = JSON.stringify({
        schema_version: "herizon.files.undo-helper-step/v1",
        helper_session_id: helperSessionId,
        undo_digest: grant.undo_digest,
        ordinal,
        step_kind: stepKind
      });
      if (Buffer.byteLength(control, "utf8") > MAX_CONTROL_BYTES) {
        throw new FileTransactionContractError("File undo helper control is too large");
      }
      child.stdin.write(control + "\n");
      if (stepKind === "stage_checkpoint_restore") {
        if (!Buffer.isBuffer(contentBytes) && !(contentBytes instanceof Uint8Array)) {
          throw new FileTransactionContractError("Edit undo checkpoint bytes are required");
        }
        const content = Buffer.from(contentBytes);
        const chunks = Math.max(1, Math.ceil(content.byteLength / MAX_EDIT_CHUNK_BYTES));
        if (content.byteLength > MAX_EDIT_BYTES || chunks > MAX_EDIT_CHUNKS) {
          throw new FileTransactionContractError("Edit undo content exceeds the helper protocol bound");
        }
        child.stdin.write(JSON.stringify({
          schema_version: "herizon.files.undo-edit-content/v1",
          helper_session_id: helperSessionId,
          undo_digest: grant.undo_digest,
          ordinal,
          bytes: content.byteLength,
          sha256: createHash("sha256").update(content).digest("hex"),
          chunks
        }) + "\n");
        for (let index = 0; index < chunks; index += 1) {
          const chunk = content.subarray(
            index * MAX_EDIT_CHUNK_BYTES,
            Math.min(content.byteLength, (index + 1) * MAX_EDIT_CHUNK_BYTES)
          );
          const line = JSON.stringify({
            schema_version: "herizon.files.undo-edit-chunk/v1",
            helper_session_id: helperSessionId,
            undo_digest: grant.undo_digest,
            ordinal,
            index,
            content_base64: chunk.toString("base64")
          });
          if (line.length > 65_536) {
            throw new FileTransactionContractError("Edit undo chunk line exceeds the helper protocol bound");
          }
          child.stdin.write(line + "\n");
        }
      }
      try {
        const result = parseStep(
          await reader.next(options.stepTimeoutMs ?? 5000, "File undo helper step"),
          grant, helperSessionId, ordinal, stepKind
        );
        nextOrdinal += 1;
        return result;
      } catch (error) {
        if (stepKind !== "validate_owned_postimage") {
          const errorCode = error instanceof NativeFileUndoHelperError
            ? error.errorCode
            : "NATIVE_UNDO_STEP_UNCERTAIN";
          throw new NativeFileUndoHelperError(
            "File undo mutation outcome is uncertain",
            errorCode,
            true
          );
        }
        throw error;
      }
    },
    async close() {
      if (closed) return;
      closed = true;
      child.stdin.write(JSON.stringify({
        schema_version: nextOrdinal === expected.length
          ? "herizon.files.undo-helper-close/v1"
          : "herizon.files.undo-helper-abort/v1",
        helper_session_id: helperSessionId,
        undo_digest: grant.undo_digest
      }) + "\n");
      child.stdin.end();
      try {
        const value = jsonAfterPrefix(
          await reader.next(options.closeTimeoutMs ?? 2000, "File undo helper close"),
          CLOSED_PREFIX, "File undo helper closed message", grant, helperSessionId
        );
        exactKeys(value, [
          "schema_version", "helper_session_id", "undo_digest"
        ], "File undo helper closed message");
        if (
          value.schema_version !== "herizon.files.undo-helper-closed/v1"
          || value.helper_session_id !== helperSessionId
          || value.undo_digest !== grant.undo_digest
        ) throw new FileTransactionContractError("File undo helper close lineage is invalid");
      } catch (error) {
        child.kill();
        throw error;
      }
    }
  };
}
