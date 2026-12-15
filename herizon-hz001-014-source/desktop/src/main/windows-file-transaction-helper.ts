import { Buffer } from "node:buffer";
import { createHash } from "node:crypto";
import {
  spawn as nodeSpawn,
  type ChildProcessWithoutNullStreams,
  type SpawnOptionsWithoutStdio
} from "node:child_process";
import { gzipSync } from "node:zlib";
import {
  FileTransactionContractError,
  type FileFact
} from "../shared/file-transaction-contracts";
import type { FileTransactionExecutionGrant } from "./windows-file-transaction";

const MAX_CHECKPOINT_BYTES = 1_048_576;
const MAX_CHECKPOINT_BASE64_CHARS = Math.ceil(MAX_CHECKPOINT_BYTES / 3) * 4;
const MAX_QUERY_BYTES = 65_536;
const MAX_PROTOCOL_BYTES = MAX_CHECKPOINT_BASE64_CHARS + 65_536;
const MAX_CONTROL_BYTES = 8192;
const MAX_EDIT_BYTES = 1_000_000;
const MAX_EDIT_CHUNK_BYTES = 48 * 1024 - 512;
const MAX_EDIT_CHUNKS = 21;
const WINDOWS_ENVIRONMENT_BLOCK_CODE_UNITS = 32_767;
const READY_PREFIX = "HERIZON_FILE_TX_READY ";
const STEP_PREFIX = "HERIZON_FILE_TX_STEP ";
const ERROR_PREFIX = "HERIZON_FILE_TX_ERROR ";
const CLOSED_PREFIX = "HERIZON_FILE_TX_CLOSED ";
const DIGEST = /^[0-9a-f]{64}$/;
const HELPER_ID = /^[0-9a-f]{32}$/;
const FILE_IDENTITY = /^fs:[0-9a-f]+:[0-9a-f]+$/;
const UNSIGNED = /^(?:0|[1-9][0-9]{0,19})$/;

export type NativeFileTransactionStepKind =
  | "validate_source"
  | "checkpoint_source"
  | "validate_destination"
  | "checkpoint_destination"
  | "park_destination"
  | "stage_edit"
  | "park_source"
  | "publish_edit"
  | "remove_edit_backup"
  | "copy_stage"
  | "publish_destination"
  | "remove_source"
  | "rename_source";

export type NativeFileTransactionEvidence =
  | { source: FileFact }
  | { source: null }
  | { staged: FileFact }
  | { source: FileFact; staged: FileFact }
  | { destination: FileFact }
  | {
      source: FileFact | null; destination?: FileFact | null;
      staged: FileFact | null; backup: FileFact | null;
    };

export type NativeFileTransactionStepResult = {
  ordinal: number;
  stepKind: NativeFileTransactionStepKind;
  evidence: NativeFileTransactionEvidence;
  contentBase64?: string;
};

export type WindowsFileTransactionHelperSession = {
  helperSessionId: string;
  runStep(
    ordinal: number,
    stepKind: NativeFileTransactionStepKind
  ): Promise<NativeFileTransactionStepResult>;
  close(): Promise<void>;
};

type SpawnAdapter = (
  command: string,
  args: readonly string[],
  options: SpawnOptionsWithoutStdio & { stdio: ["pipe", "pipe", "pipe"] }
) => ChildProcessWithoutNullStreams;

export class NativeFileTransactionError extends FileTransactionContractError {
  constructor(
    message: string,
    readonly errorCode: string,
    readonly mayHaveMutated: boolean
  ) {
    super(message);
    this.name = "NativeFileTransactionError";
  }
}

/*
 * This is the only native program text used for a transaction. Per-transaction
 * data arrives as bounded base64 JSON in the environment. Every filesystem
 * component below the registered root is opened one leaf at a time with
 * NtCreateFile and the parent handle as RootDirectory; reparse points are
 * opened rather than followed, rejected, and all handles stay open until the
 * main process independently observes the postimage and closes the helper.
 */
const FILE_TRANSACTION_SCRIPT = String.raw`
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

public sealed class HerizonFileFact {
    public string sha256 { get; set; }
    public long bytes { get; set; }
    public string mtime_ns { get; set; }
    public string file_identity { get; set; }
}

public static class HerizonNativeFileTransaction {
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
    private const uint FILE_ATTRIBUTE_HIDDEN = 0x00000002;
    private const uint FILE_ATTRIBUTE_NORMAL = 0x00000080;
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
        public ushort Length;
        public ushort MaximumLength;
        public IntPtr Buffer;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct OBJECT_ATTRIBUTES {
        public int Length;
        public IntPtr RootDirectory;
        public IntPtr ObjectName;
        public uint Attributes;
        public IntPtr SecurityDescriptor;
        public IntPtr SecurityQualityOfService;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct IO_STATUS_BLOCK {
        public IntPtr Status;
        public UIntPtr Information;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct FILETIME { public uint Low; public uint High; }
    [StructLayout(LayoutKind.Sequential)]
    private struct BY_HANDLE_FILE_INFORMATION {
        public uint Attributes;
        public FILETIME CreationTime;
        public FILETIME LastAccessTime;
        public FILETIME LastWriteTime;
        public uint VolumeSerial;
        public uint FileSizeHigh;
        public uint FileSizeLow;
        public uint NumberOfLinks;
        public uint FileIndexHigh;
        public uint FileIndexLow;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct FILE_BASIC_INFO {
        public long CreationTime;
        public long LastAccessTime;
        public long LastWriteTime;
        public long ChangeTime;
        public uint FileAttributes;
    }

    [DllImport("ntdll.dll")]
    private static extern int NtCreateFile(
        out IntPtr fileHandle, uint desiredAccess, ref OBJECT_ATTRIBUTES objectAttributes,
        out IO_STATUS_BLOCK ioStatusBlock, IntPtr allocationSize, uint fileAttributes,
        uint shareAccess, uint createDisposition, uint createOptions,
        IntPtr eaBuffer, uint eaLength);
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
        SafeFileHandle handle, int informationClass, IntPtr information,
        uint bufferSize);

    private static void ValidateLeaf(string leaf) {
        if (String.IsNullOrEmpty(leaf) || leaf.Length > 255 || leaf == "." || leaf == ".." ||
            leaf.IndexOf('\\') >= 0 || leaf.IndexOf('/') >= 0 || leaf.IndexOf(':') >= 0 ||
            leaf.EndsWith(" ", StringComparison.Ordinal) || leaf.EndsWith(".", StringComparison.Ordinal)) {
            throw new InvalidOperationException("component name invalid");
        }
        foreach (char value in leaf) {
            if (value < 32 || value == 127) throw new InvalidOperationException("component name invalid");
        }
    }

    public static SafeFileHandle OpenRoot(string path) {
        SafeFileHandle handle = CreateFileW(
            path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero,
            OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
            IntPtr.Zero);
        if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
        return handle;
    }

    private static SafeFileHandle OpenRelative(
        SafeFileHandle parent, string leaf, bool directory, bool deleteAccess,
        bool writeAccess, bool create, uint attributes) {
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
            OBJECT_ATTRIBUTES attributesValue = new OBJECT_ATTRIBUTES();
            attributesValue.Length = Marshal.SizeOf(typeof(OBJECT_ATTRIBUTES));
            attributesValue.RootDirectory = parent.DangerousGetHandle();
            attributesValue.ObjectName = unicodeBuffer;
            attributesValue.Attributes = OBJ_CASE_INSENSITIVE;
            uint access = SYNCHRONIZE | FILE_READ_ATTRIBUTES;
            if (directory) access |= FILE_LIST_DIRECTORY;
            else access |= GENERIC_READ;
            if (!directory && (create || writeAccess)) access |= GENERIC_WRITE;
            if (!directory && (create || deleteAccess)) access |= DELETE;
            uint options = FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT |
                FILE_OPEN_FOR_BACKUP_INTENT |
                (directory ? FILE_DIRECTORY_FILE : FILE_NON_DIRECTORY_FILE);
            IO_STATUS_BLOCK ioStatus;
            IntPtr raw;
            int status = NtCreateFile(
                out raw, access, ref attributesValue, out ioStatus, IntPtr.Zero,
                attributes, directory ? FILE_SHARE_READ | FILE_SHARE_WRITE : FILE_SHARE_READ,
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
        return OpenRelative(
            parent, leaf, false, true, true, true,
            FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_TEMPORARY);
    }
    public static SafeFileHandle CloneMetadataStage(
        string sourcePath, SafeFileHandle parent, string leaf) {
        ValidateLeaf(leaf);
        string destinationPath = Path.Combine(FinalPath(parent), leaf);
        if (!CopyFileW(sourcePath, destinationPath, true)) {
            int code = Marshal.GetLastWin32Error();
            if (code == 80 || code == 183) {
                throw new InvalidOperationException("edit artifact collision");
            }
            throw new Win32Exception(code);
        }
        return OpenWritableFile(parent, leaf);
    }

    private static BY_HANDLE_FILE_INFORMATION Information(SafeFileHandle handle) {
        BY_HANDLE_FILE_INFORMATION information;
        if (!GetFileInformationByHandle(handle, out information)) {
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }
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
        if (length == 0 || length >= buffer.Capacity) {
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }
        string value = buffer.ToString();
        return value.StartsWith(@"\\?\", StringComparison.Ordinal) ? value.Substring(4) : value;
    }
    private static SafeFileHandle Duplicate(SafeFileHandle handle) {
        SafeFileHandle duplicate;
        IntPtr process = GetCurrentProcess();
        if (!DuplicateHandle(
            process, handle, process, out duplicate, 0, false, DUPLICATE_SAME_ACCESS)) {
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }
        return duplicate;
    }
    public static HerizonFileFact Describe(SafeFileHandle handle) {
        BY_HANDLE_FILE_INFORMATION information = Information(handle);
        if ((information.Attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0) {
            throw new InvalidOperationException("reparse point refused");
        }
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
        return new HerizonFileFact {
            sha256 = digest,
            bytes = size,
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
            input.Position = 0;
            output.Position = 0;
            output.SetLength(0);
            byte[] buffer = new byte[65536];
            long total = 0;
            int count;
            while ((count = input.Read(buffer, 0, buffer.Length)) > 0) {
                total += count;
                if (total > maximum) throw new InvalidOperationException("source exceeds 1 MiB");
                output.Write(buffer, 0, count);
            }
            output.Flush(true);
        }
    }
    public static void WriteExact(SafeFileHandle destination, byte[] content, long maximum) {
        if (content == null || content.LongLength > maximum) {
            throw new InvalidOperationException("edit content exceeds bound");
        }
        using (SafeFileHandle destinationCopy = Duplicate(destination))
        using (FileStream output = new FileStream(destinationCopy, FileAccess.ReadWrite, 65536, false)) {
            output.Position = 0;
            output.SetLength(0);
            output.Write(content, 0, content.Length);
            output.Flush(true);
        }
    }
    public static string ReadExactBase64(SafeFileHandle source, long maximum) {
        using (SafeFileHandle sourceCopy = Duplicate(source))
        using (FileStream input = new FileStream(sourceCopy, FileAccess.Read, 65536, false)) {
            if (input.Length > maximum || input.Length > Int32.MaxValue) {
                throw new InvalidOperationException("source exceeds 1 MiB");
            }
            input.Position = 0;
            byte[] content = new byte[(int)input.Length];
            int offset = 0;
            while (offset < content.Length) {
                int count = input.Read(content, offset, content.Length - offset);
                if (count <= 0) throw new EndOfStreamException("checkpoint source ended early");
                offset += count;
            }
            if (input.ReadByte() >= 0) throw new InvalidOperationException("source exceeds 1 MiB");
            return Convert.ToBase64String(content);
        }
    }
    public static bool DestinationAbsent(SafeFileHandle parent, string leaf) {
        try {
            using (SafeFileHandle existing = OpenFile(parent, leaf, false)) { return false; }
        } catch (Win32Exception error) {
            if (error.NativeErrorCode == 2 || error.NativeErrorCode == 3) return true;
            throw new InvalidOperationException("destination collision");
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
            Marshal.WriteByte(buffer, 0, 0);
            Marshal.WriteIntPtr(buffer, rootOffset, destinationParent.DangerousGetHandle());
            Marshal.WriteInt32(buffer, lengthOffset, name.Length);
            Marshal.Copy(name, 0, new IntPtr(buffer.ToInt64() + nameOffset), name.Length);
            IO_STATUS_BLOCK ioStatus;
            int status = NtSetInformationFile(
                source, out ioStatus, buffer, (uint)bufferSize,
                FILE_RENAME_INFORMATION_CLASS);
            if (status < 0) {
                int code = (int)RtlNtStatusToDosError(status);
                if (code == 80 || code == 183) throw new InvalidOperationException("destination collision");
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
            Marshal.WriteInt32(buffer, 0, unchecked((int)(
                FILE_RENAME_FLAG_REPLACE_IF_EXISTS | FILE_RENAME_FLAG_POSIX_SEMANTICS)));
            Marshal.WriteIntPtr(buffer, rootOffset, destinationParent.DangerousGetHandle());
            Marshal.WriteInt32(buffer, lengthOffset, name.Length);
            Marshal.Copy(name, 0, new IntPtr(buffer.ToInt64() + nameOffset), name.Length);
            IO_STATUS_BLOCK ioStatus;
            int status = NtSetInformationFile(
                source, out ioStatus, buffer, (uint)bufferSize,
                FILE_RENAME_INFORMATION_EX_CLASS);
            if (status < 0) throw new Win32Exception((int)RtlNtStatusToDosError(status));
        } finally { Marshal.FreeHGlobal(buffer); }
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
            if (!SetFileInformationByHandle(handle, FILE_BASIC_INFO_CLASS, buffer, (uint)size)) {
                throw new Win32Exception(Marshal.GetLastWin32Error());
            }
        } finally { Marshal.FreeHGlobal(buffer); }
    }
    public static void DeleteByHandle(SafeFileHandle handle) {
        IntPtr buffer = Marshal.AllocHGlobal(1);
        try {
            Marshal.WriteByte(buffer, 0, 1);
            if (!SetFileInformationByHandle(handle, FILE_DISPOSITION_INFO_CLASS, buffer, 1)) {
                throw new Win32Exception(Marshal.GetLastWin32Error());
            }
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
function Assert-Fact($actual, $expected, [bool] $exact) {
    foreach ($field in @('sha256','bytes')) {
        if ([string] $actual.$field -cne [string] $expected.$field) { throw 'file content mismatch' }
    }
    if ($exact) {
        foreach ($field in @('mtime_ns','file_identity')) {
            if ([string] $actual.$field -cne [string] $expected.$field) { throw 'file precondition mismatch' }
        }
    }
}
function Leaf([string] $reference) {
    $parts = @($reference -split '/')
    return [string] $parts[$parts.Count - 1]
}
function Open-Root($root, $leases) {
    Assert-ExactKeys $root @('root_id','root_path','root_binding_digest','file_identity') 'root'
    $handle = [HerizonNativeFileTransaction]::OpenRoot([string] $root.root_path)
    try {
        if ([HerizonNativeFileTransaction]::IsReparse($handle)) { throw 'reparse point refused' }
        Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($handle)) ([string] $root.root_path)
        Assert-Equal ([HerizonNativeFileTransaction]::Identity($handle)) ([string] $root.file_identity) 'root identity'
        $leases.Add($handle)
        return $handle
    } catch { $handle.Dispose(); throw }
}
function Open-Components($rootHandle, $components, [bool] $deleteLeaf, $leases) {
    $parent = $rootHandle
    for ($index = 0; $index -lt $components.Count; $index++) {
        $component = $components[$index]
        Assert-ExactKeys $component @('document_ref','kind','file_identity') 'component'
        $isFile = ([string] $component.kind -ceq 'file')
        $handle = if ($isFile) {
            $script:sourceParentHandle = $parent
            [HerizonNativeFileTransaction]::OpenFile($parent, (Leaf ([string] $component.document_ref)), $deleteLeaf)
        } else {
            [HerizonNativeFileTransaction]::OpenDirectory($parent, (Leaf ([string] $component.document_ref)))
        }
        try {
            if ([HerizonNativeFileTransaction]::IsReparse($handle)) { throw 'reparse point refused' }
            Assert-Equal ([HerizonNativeFileTransaction]::Identity($handle)) ([string] $component.file_identity) 'component identity'
            $leases.Add($handle)
            $parent = $handle
        } catch { $handle.Dispose(); throw }
    }
    return $parent
}
function Write-Protocol([string] $prefix, $value) {
    [Console]::Out.WriteLine($prefix + ($value | ConvertTo-Json -Compress -Depth 6))
    [Console]::Out.Flush()
}
function Read-EditBytes($query, [string] $helperSessionId, [int] $ordinal) {
    $headerLine = [HerizonNativeFileTransaction]::ReadBoundedLine(65536)
    if ($null -eq $headerLine) { throw 'edit header missing' }
    $header = $headerLine | ConvertFrom-Json
    Assert-ExactKeys $header @(
        'schema_version','helper_session_id','request_digest','ordinal','bytes','sha256','chunks'
    ) 'edit header'
    if (
        [string] $header.schema_version -cne 'herizon.files.edit-content/v1' -or
        [string] $header.helper_session_id -cne $helperSessionId -or
        [string] $header.request_digest -cne [string] $query.request_digest -or
        [int] $header.ordinal -ne $ordinal -or
        [long] $header.bytes -ne [long] $query.edit_new.bytes -or
        [string] $header.sha256 -cne [string] $query.edit_new.sha256 -or
        [int] $header.chunks -lt 1 -or [int] $header.chunks -gt 21
    ) { throw 'edit header invalid' }
    $stream = [IO.MemoryStream]::new()
    try {
        for ($index = 0; $index -lt [int] $header.chunks; $index++) {
            $chunkLine = [HerizonNativeFileTransaction]::ReadBoundedLine(65536)
            if ($null -eq $chunkLine) { throw 'edit chunk missing' }
            $chunk = $chunkLine | ConvertFrom-Json
            Assert-ExactKeys $chunk @(
                'schema_version','helper_session_id','request_digest','ordinal','index','content_base64'
            ) 'edit chunk'
            if (
                [string] $chunk.schema_version -cne 'herizon.files.edit-chunk/v1' -or
                [string] $chunk.helper_session_id -cne $helperSessionId -or
                [string] $chunk.request_digest -cne [string] $query.request_digest -or
                [int] $chunk.ordinal -ne $ordinal -or [int] $chunk.index -ne $index -or
                -not ($chunk.content_base64 -is [string])
            ) { throw 'edit chunk lineage invalid' }
            $bytes = [Convert]::FromBase64String([string] $chunk.content_base64)
            if ($bytes.Length -gt 49152 -or [Convert]::ToBase64String($bytes) -cne [string] $chunk.content_base64) {
                throw 'edit chunk encoding invalid'
            }
            $stream.Write($bytes, 0, $bytes.Length)
            if ($stream.Length -gt 1000000 -or $stream.Length -gt [long] $header.bytes) {
                throw 'edit content exceeds bound'
            }
        }
        $content = $stream.ToArray()
        if ($content.Length -ne [long] $header.bytes) { throw 'edit content length mismatch' }
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $actual = ([BitConverter]::ToString($sha.ComputeHash($content))).Replace('-','').ToLowerInvariant() }
        finally { $sha.Dispose() }
        if ($actual -cne [string] $header.sha256) { throw 'edit content digest mismatch' }
        return $content
    } finally { $stream.Dispose() }
}

$helperSessionId = [Guid]::NewGuid().ToString('N')
$requestDigest = ''
$transactionId = ''
$mayHaveMutated = $false
$stage = $null
$published = $false
$sourceParked = $false
$backupRemoved = $false
$stageName = $null
$backupName = $null
$destinationHandle = $null
$destinationParked = $false
$leases = [Collections.Generic.List[IDisposable]]::new()
$completed = $false
$errorResult = $null
try {
    $queryText = [Text.Encoding]::UTF8.GetString(
        [Convert]::FromBase64String([string] $env:HERIZON_FILE_TX_QUERY_B64))
    if ([Text.Encoding]::UTF8.GetByteCount($queryText) -gt 65536) { throw 'query too large' }
    $query = $queryText | ConvertFrom-Json
    Assert-ExactKeys $query @(
        'schema_version','transaction_id','request_digest','operation','expires_at',
        'source_path','destination_path','destination_leaf','destination_policy','destination_precondition','source_root','destination_root',
        'source_components','destination_components','source_precondition','maximum_bytes','edit_new','move_mode'
    ) 'query'
    if ([string] $query.schema_version -cne 'herizon.files.helper-query/v1') { throw 'query version invalid' }
    $requestDigest = [string] $query.request_digest
    $transactionId = [string] $query.transaction_id
    if ([long] $query.maximum_bytes -notin @(1000000,1048576)) { throw 'maximum bytes invalid' }
    Assert-ExactKeys $query.source_precondition @('sha256','bytes','mtime_ns','file_identity') 'source precondition'
    if ([long] $query.source_precondition.bytes -gt [long] $query.maximum_bytes) { throw 'source exceeds 1 MiB' }
    $sourceRoot = Open-Root $query.source_root $leases
    $destinationRoot = if ([string] $query.destination_root.root_id -ceq [string] $query.source_root.root_id) {
        Assert-Equal ([string] $query.destination_root.root_path) ([string] $query.source_root.root_path) 'shared root path'
        Assert-Equal ([string] $query.destination_root.file_identity) ([string] $query.source_root.file_identity) 'shared root identity'
        $sourceRoot
    } else { Open-Root $query.destination_root $leases }
    if ([string] $query.operation -ceq 'move') {
        $actualMoveMode = if (
            [HerizonNativeFileTransaction]::VolumeSerial($sourceRoot) -ceq
            [HerizonNativeFileTransaction]::VolumeSerial($destinationRoot)
        ) { 'atomic' } else { 'saga' }
        if ([string] $query.move_mode -cne $actualMoveMode) { throw 'move mode mismatch' }
    } elseif ($null -ne $query.move_mode) { throw 'move mode invalid' }
    $sourceHandle = Open-Components $sourceRoot @($query.source_components) ([string] $query.operation -in @('edit','move','rename')) $leases
    $destinationParent = if (@($query.destination_components).Count -eq 0) {
        $destinationRoot
    } else { Open-Components $destinationRoot @($query.destination_components) $false $leases }
    Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($sourceHandle)) ([string] $query.source_path)
    Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($destinationParent)) ([IO.Path]::GetDirectoryName([string] $query.destination_path))
    $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
    Assert-Fact $sourceFact $query.source_precondition $true
    $destinationLeaf = [string] $query.destination_leaf
    if ([string] $query.operation -cne 'edit') {
        if ([string] $query.destination_policy -ceq 'replace') {
            Assert-ExactKeys $query.destination_precondition @('sha256','bytes','mtime_ns','file_identity') 'destination precondition'
            if ([long] $query.destination_precondition.bytes -gt 1048576) { throw 'destination exceeds 1 MiB' }
            $destinationHandle = [HerizonNativeFileTransaction]::OpenFile(
                $destinationParent, $destinationLeaf, $true)
            $leases.Add($destinationHandle)
            Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($destinationHandle)) ([string] $query.destination_path)
            Assert-Fact ([HerizonNativeFileTransaction]::Describe($destinationHandle)) $query.destination_precondition $true
            $hash = [Security.Cryptography.SHA256]::Create()
            try {
                $artifactToken = ([BitConverter]::ToString(
                    $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($transactionId))
                )).Replace('-','').ToLowerInvariant().Substring(0,32)
            } finally { $hash.Dispose() }
            $stageName = '.herizon-replace-stage-' + $artifactToken + '.tmp'
            $backupName = '.herizon-replace-backup-' + $artifactToken + '.tmp'
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $stageName) -or
                -not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $backupName)) {
                throw 'replace artifact collision'
            }
        } elseif ([string] $query.destination_policy -ceq 'refuse') {
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'destination collision'
            }
            if (
                [string] $query.operation -ceq 'copy' -or
                ([string] $query.operation -ceq 'move' -and [string] $query.move_mode -ceq 'saga')
            ) {
                $hash = [Security.Cryptography.SHA256]::Create()
                try {
                    $artifactToken = ([BitConverter]::ToString(
                        $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($transactionId))
                    )).Replace('-','').ToLowerInvariant().Substring(0,32)
                } finally { $hash.Dispose() }
                $stageName = '.herizon-copy-stage-' + $artifactToken + '.tmp'
                if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $stageName)) {
                    throw 'copy stage artifact collision'
                }
            }
        } else { throw 'destination policy invalid' }
    } elseif ($null -ne $query.destination_policy -or $null -ne $query.destination_precondition) {
        throw 'edit destination policy invalid'
    }
    if ([string] $query.operation -ceq 'edit') {
        Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($destinationParent)) ([IO.Path]::GetDirectoryName([string] $query.source_path))
        Assert-ExactKeys $query.edit_new @('sha256','bytes') 'edit new'
        if ([long] $query.edit_new.bytes -gt 1000000) { throw 'edit content exceeds bound' }
        $hash = [Security.Cryptography.SHA256]::Create()
        try {
            $artifactToken = ([BitConverter]::ToString(
                $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($transactionId))
            )).Replace('-','').ToLowerInvariant().Substring(0,32)
        } finally { $hash.Dispose() }
        $stageName = '.herizon-edit-stage-' + $artifactToken + '.tmp'
        $backupName = '.herizon-edit-backup-' + $artifactToken + '.tmp'
        if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $stageName) -or
            -not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $backupName)) {
            throw 'edit artifact collision'
        }
        $nativeSteps = @(
            'validate_source','checkpoint_source','stage_edit','park_source',
            'publish_edit','remove_edit_backup'
        )
    } elseif ([string] $query.operation -ceq 'rename') {
        Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($destinationParent)) ([IO.Path]::GetDirectoryName([string] $query.source_path))
        $nativeSteps = if ([string] $query.destination_policy -ceq 'replace') {
            @('validate_source','checkpoint_source','validate_destination','checkpoint_destination','park_destination','rename_source')
        } else { @('validate_source','checkpoint_source','rename_source') }
    } elseif ([string] $query.operation -ceq 'copy') {
        $nativeSteps = if ([string] $query.destination_policy -ceq 'replace') {
            @('validate_source','copy_stage','validate_destination','checkpoint_destination','park_destination','publish_destination')
        } else { @('validate_source','copy_stage','publish_destination') }
    } elseif ([string] $query.operation -ceq 'move') {
        $nativeSteps = if ([string] $query.move_mode -ceq 'atomic') {
            if ([string] $query.destination_policy -ceq 'replace') {
                @('validate_source','checkpoint_source','validate_destination','checkpoint_destination','park_destination','rename_source')
            } else { @('validate_source','checkpoint_source','rename_source') }
        } else {
            if ([string] $query.destination_policy -ceq 'replace') {
                @('validate_source','checkpoint_source','copy_stage','validate_destination','checkpoint_destination','park_destination','publish_destination','remove_source')
            } else { @('validate_source','checkpoint_source','copy_stage','publish_destination','remove_source') }
        }
    } else { throw 'operation invalid' }
    Write-Protocol 'HERIZON_FILE_TX_READY ' ([ordered]@{
        schema_version = 'herizon.files.helper-ready/v1'
        helper_session_id = $helperSessionId
        request_digest = $requestDigest
        transaction_id = $transactionId
        operation = [string] $query.operation
    })
    $aborted = $false
    for ($ordinal = 0; $ordinal -lt $nativeSteps.Count; $ordinal++) {
        $line = [HerizonNativeFileTransaction]::ReadBoundedLine(8192)
        if ($null -eq $line) { throw 'control stream closed' }
        $control = $line | ConvertFrom-Json
        if ([string] $control.schema_version -ceq 'herizon.files.helper-abort/v1') {
            Assert-ExactKeys $control @(
                'schema_version','helper_session_id','request_digest'
            ) 'abort control'
            if (
                [string] $control.helper_session_id -cne $helperSessionId -or
                [string] $control.request_digest -cne $requestDigest
            ) { throw 'abort control lineage invalid' }
            $aborted = $true
            break
        }
        Assert-ExactKeys $control @(
            'schema_version','helper_session_id','request_digest','ordinal','step_kind'
        ) 'step control'
        if (
            [string] $control.schema_version -cne 'herizon.files.helper-step/v1' -or
            [string] $control.helper_session_id -cne $helperSessionId -or
            [string] $control.request_digest -cne $requestDigest -or
            [int] $control.ordinal -ne $ordinal -or
            [string] $control.step_kind -cne [string] $nativeSteps[$ordinal]
        ) { throw 'step control lineage invalid' }
        $expires = [datetime]::ParseExact(
            [string] $query.expires_at, 'yyyy-MM-ddTHH:mm:ss.fffZ',
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::AssumeUniversal
        ).ToUniversalTime()
        if ([datetime]::UtcNow -gt $expires) { throw 'transaction grant expired' }
        $stepKind = [string] $nativeSteps[$ordinal]
        if ($stepKind -ceq 'validate_source') {
            $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $sourceFact $query.source_precondition $true
            $evidence = [ordered]@{ source = $sourceFact }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'checkpoint_source') {
            $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $sourceFact $query.source_precondition $true
            $contentBase64 = [HerizonNativeFileTransaction]::ReadExactBase64(
                $sourceHandle, [long] $query.maximum_bytes)
            $evidence = [ordered]@{ source = $sourceFact }
        } elseif ($stepKind -ceq 'validate_destination') {
            if ($null -eq $destinationHandle -or $destinationParked) { throw 'replace destination state invalid' }
            $destinationFact = [HerizonNativeFileTransaction]::Describe($destinationHandle)
            Assert-Fact $destinationFact $query.destination_precondition $true
            $evidence = [ordered]@{ destination = $destinationFact }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'checkpoint_destination') {
            if ($null -eq $destinationHandle -or $destinationParked) { throw 'replace destination state invalid' }
            $destinationFact = [HerizonNativeFileTransaction]::Describe($destinationHandle)
            Assert-Fact $destinationFact $query.destination_precondition $true
            $contentBase64 = [HerizonNativeFileTransaction]::ReadExactBase64(
                $destinationHandle, 1048576)
            $evidence = [ordered]@{ destination = $destinationFact }
        } elseif ($stepKind -ceq 'park_destination') {
            if ($null -eq $destinationHandle -or $destinationParked -or $published) {
                throw 'replace destination state invalid'
            }
            $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $sourceFact $query.source_precondition $true
            $destinationFact = [HerizonNativeFileTransaction]::Describe($destinationHandle)
            Assert-Fact $destinationFact $query.destination_precondition $true
            $stageFact = if ($null -eq $stage) { $null } else {
                [HerizonNativeFileTransaction]::Describe($stage)
            }
            if ($null -ne $stageFact) { Assert-Fact $stageFact $query.source_precondition $false }
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $backupName)) {
                throw 'replace artifact collision'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileTransaction]::RenameRelative(
                $destinationHandle, $destinationParent, $backupName)
            $destinationParked = $true
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'parked destination name is not absent'
            }
            $backupFact = [HerizonNativeFileTransaction]::Describe($destinationHandle)
            Assert-Fact $backupFact $query.destination_precondition $true
            $evidence = [ordered]@{
                source = $sourceFact; destination = $null; staged = $stageFact; backup = $backupFact
            }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'stage_edit') {
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $stageName) -or
                -not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $backupName)) {
                throw 'edit artifact collision'
            }
            $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $sourceFact $query.source_precondition $true
            $mayHaveMutated = $true
            $stage = [HerizonNativeFileTransaction]::CloneMetadataStage(
                [string] $query.source_path, $destinationParent, $stageName)
            $leases.Add($stage)
            $content = Read-EditBytes $query $helperSessionId $ordinal
            [HerizonNativeFileTransaction]::WriteExact($stage, $content, 1000000)
            $stageFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $stageFact $query.edit_new $false
            $evidence = [ordered]@{
                source = $sourceFact; staged = $stageFact; backup = $null
            }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'park_source') {
            if ($null -eq $stage -or $sourceParked -or $published) {
                throw 'edit stage state invalid'
            }
            $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $sourceFact $query.source_precondition $true
            $stageFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $stageFact $query.edit_new $false
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $backupName)) {
                throw 'edit artifact collision'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileTransaction]::RenameRelative(
                $sourceHandle, $destinationParent, $backupName)
            $sourceParked = $true
            $backupPath = [IO.Path]::Combine(
                [HerizonNativeFileTransaction]::FinalPath($destinationParent), $backupName)
            Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($sourceHandle)) $backupPath
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'parked source name is not absent'
            }
            $backupFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $backupFact $query.source_precondition $true
            $evidence = [ordered]@{
                source = $null; staged = $stageFact; backup = $backupFact
            }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'publish_edit') {
            if ($null -eq $stage -or -not $sourceParked -or $published) {
                throw 'edit park state invalid'
            }
            $stageFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $stageFact $query.edit_new $false
            $backupFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $backupFact $query.source_precondition $true
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'edit publish collision'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileTransaction]::RenameRelative(
                $stage, $destinationParent, $destinationLeaf)
            $published = $true
            Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($stage)) ([string] $query.source_path)
            $editedFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $editedFact $query.edit_new $false
            $evidence = [ordered]@{
                source = $editedFact; staged = $null; backup = $backupFact
            }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'remove_edit_backup') {
            if ($null -eq $stage -or -not $published -or $backupRemoved) {
                throw 'edit publish state invalid'
            }
            $editedFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $editedFact $query.edit_new $false
            $backupFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $backupFact $query.source_precondition $true
            $mayHaveMutated = $true
            [HerizonNativeFileTransaction]::DeleteByHandle($sourceHandle)
            [void] $leases.Remove($sourceHandle)
            $sourceHandle.Dispose()
            $sourceHandle = $null
            $backupRemoved = $true
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $backupName)) {
                throw 'edit backup removal not observed'
            }
            $evidence = [ordered]@{
                source = $editedFact; staged = $null; backup = $null
            }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'copy_stage') {
            if ($null -eq $stageName) { throw 'copy stage name unavailable' }
            $stage = [HerizonNativeFileTransaction]::CreateStage($destinationParent, $stageName)
            $leases.Add($stage)
            [HerizonNativeFileTransaction]::CopyExact($sourceHandle, $stage, [long] $query.maximum_bytes)
            $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $sourceFact $query.source_precondition $true
            $stageFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $stageFact $query.source_precondition $false
            $evidence = if ([string] $query.destination_policy -ceq 'replace') {
                [ordered]@{ source = $sourceFact; staged = $stageFact }
            } else {
                [ordered]@{ staged = $stageFact }
            }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'publish_destination') {
            if ($null -eq $stage) { throw 'copy stage missing' }
            if ([string] $query.destination_policy -ceq 'replace' -and -not $destinationParked) {
                throw 'replace destination was not parked'
            }
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'destination collision'
            }
            [HerizonNativeFileTransaction]::ClearTransientAttributes($stage)
            $mayHaveMutated = $true
            [HerizonNativeFileTransaction]::RenameRelative($stage, $destinationParent, $destinationLeaf)
            $published = $true
            Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($stage)) ([string] $query.destination_path)
            $destinationFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $destinationFact $query.source_precondition $false
            if ([string] $query.destination_policy -ceq 'replace') {
                $sourceFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
                Assert-Fact $sourceFact $query.source_precondition $true
                $backupFact = [HerizonNativeFileTransaction]::Describe($destinationHandle)
                Assert-Fact $backupFact $query.destination_precondition $true
                $evidence = [ordered]@{
                    source = $sourceFact; destination = $destinationFact
                    staged = $null; backup = $backupFact
                }
            } else { $evidence = [ordered]@{ destination = $destinationFact } }
            $contentBase64 = $null
        } elseif ($stepKind -ceq 'remove_source') {
            if (-not $published) { throw 'destination publish missing' }
            $destinationFact = [HerizonNativeFileTransaction]::Describe($stage)
            Assert-Fact $destinationFact $query.source_precondition $false
            $mayHaveMutated = $true
            [HerizonNativeFileTransaction]::DeleteByHandle($sourceHandle)
            [void] $leases.Remove($sourceHandle)
            $sourceHandle.Dispose()
            $sourceHandle = $null
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent(
                $sourceParentHandle, (Leaf ([string] $query.source_components[-1].document_ref)))) {
                throw 'source removal not observed'
            }
            if ([string] $query.destination_policy -ceq 'replace') {
                $destinationFact = [HerizonNativeFileTransaction]::Describe($stage)
                $backupFact = [HerizonNativeFileTransaction]::Describe($destinationHandle)
                Assert-Fact $backupFact $query.destination_precondition $true
                $evidence = [ordered]@{
                    source = $null; destination = $destinationFact
                    staged = $null; backup = $backupFact
                }
            } else { $evidence = [ordered]@{ source = $null } }
            $contentBase64 = $null
        } else {
            if ([string] $query.destination_policy -ceq 'replace' -and -not $destinationParked) {
                throw 'replace destination was not parked'
            }
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'destination collision'
            }
            $mayHaveMutated = $true
            [HerizonNativeFileTransaction]::RenameRelative($sourceHandle, $destinationParent, $destinationLeaf)
            Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($sourceHandle)) ([string] $query.destination_path)
            $destinationFact = [HerizonNativeFileTransaction]::Describe($sourceHandle)
            Assert-Fact $destinationFact $query.source_precondition $true
            $published = $true
            if ([string] $query.destination_policy -ceq 'replace') {
                $backupFact = [HerizonNativeFileTransaction]::Describe($destinationHandle)
                Assert-Fact $backupFact $query.destination_precondition $true
                $evidence = [ordered]@{
                    source = $null; destination = $destinationFact
                    staged = $null; backup = $backupFact
                }
            } else { $evidence = [ordered]@{ destination = $destinationFact } }
            $contentBase64 = $null
        }
        $stepResult = [ordered]@{
            schema_version = 'herizon.files.helper-step-result/v1'
            helper_session_id = $helperSessionId
            request_digest = $requestDigest
            transaction_id = $transactionId
            ordinal = $ordinal
            step_kind = $stepKind
            verification = 'CONFIRMED'
            evidence = $evidence
        }
        if ($stepKind -in @('checkpoint_source','checkpoint_destination')) {
            $stepResult['content_base64'] = $contentBase64
        }
        Write-Protocol 'HERIZON_FILE_TX_STEP ' $stepResult
        $mayHaveMutated = $false
    }
    if (-not $aborted) {
        $closeLine = [HerizonNativeFileTransaction]::ReadBoundedLine(8192)
        if ($null -eq $closeLine) { throw 'control stream closed' }
        $close = $closeLine | ConvertFrom-Json
        Assert-ExactKeys $close @(
            'schema_version','helper_session_id','request_digest'
        ) 'close control'
        if (
            [string] $close.schema_version -cne 'herizon.files.helper-close/v1' -or
            [string] $close.helper_session_id -cne $helperSessionId -or
            [string] $close.request_digest -cne $requestDigest
        ) { throw 'close control lineage invalid' }
    }
    $completed = $true
} catch {
    $message = [string] $_.Exception.Message
    $nativeError = $_.Exception
    while ($null -ne $nativeError.InnerException) { $nativeError = $nativeError.InnerException }
    $errorCode = if ($message -match 'destination collision') { 'DESTINATION_COLLISION' }
        elseif ($message -match 'reparse point') { 'REPARSE_POINT_REFUSED' }
        elseif ($message -match 'identity|precondition|content') { 'PRECONDITION_CHANGED' }
        elseif ($message -match 'expired') { 'GRANT_EXPIRED' }
        elseif ($nativeError -is [ComponentModel.Win32Exception]) {
            'NATIVE_WIN32_' + [string] $nativeError.NativeErrorCode
        }
        else { 'NATIVE_REJECTED' }
    $errorResult = [ordered]@{
        schema_version = 'herizon.files.helper-error/v1'
        helper_session_id = $helperSessionId
        request_digest = $requestDigest
        transaction_id = $transactionId
        error_code = $errorCode
        may_have_mutated = [bool] $mayHaveMutated
    }
} finally {
    $cleanupFailed = $false
    $rollbackFailed = $false
    if ([string] $query.operation -ceq 'edit' -and $sourceParked -and -not $published) {
        try {
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'edit rollback collision'
            }
            [HerizonNativeFileTransaction]::RenameRelative(
                $sourceHandle, $destinationParent, $destinationLeaf)
            Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($sourceHandle)) ([string] $query.source_path)
            Assert-Fact ([HerizonNativeFileTransaction]::Describe($sourceHandle)) $query.source_precondition $true
            $sourceParked = $false
        } catch { $rollbackFailed = $true }
    }
    if ([string] $query.operation -cne 'edit' -and
        [string] $query.destination_policy -ceq 'replace' -and
        $destinationParked -and -not $published) {
        try {
            if (-not [HerizonNativeFileTransaction]::DestinationAbsent($destinationParent, $destinationLeaf)) {
                throw 'replace rollback collision'
            }
            [HerizonNativeFileTransaction]::RenameRelative(
                $destinationHandle, $destinationParent, $destinationLeaf)
            Assert-FinalPath ([HerizonNativeFileTransaction]::FinalPath($destinationHandle)) ([string] $query.destination_path)
            Assert-Fact ([HerizonNativeFileTransaction]::Describe($destinationHandle)) $query.destination_precondition $true
            $destinationParked = $false
        } catch { $rollbackFailed = $true }
    }
    if ($null -ne $stage -and -not $published) {
        try { [HerizonNativeFileTransaction]::DeleteByHandle($stage) }
        catch { $cleanupFailed = $true }
    }
    for ($index = $leases.Count - 1; $index -ge 0; $index--) {
        try { $leases[$index].Dispose() } catch {}
    }
    if ($rollbackFailed) {
        $rollbackErrorCode = if ([string] $query.destination_policy -ceq 'replace') {
            'REPLACE_ROLLBACK_UNCERTAIN'
        } else { 'EDIT_ROLLBACK_UNCERTAIN' }
        $completed = $false
        $errorResult = [ordered]@{
            schema_version = 'herizon.files.helper-error/v1'
            helper_session_id = $helperSessionId
            request_digest = $requestDigest
            transaction_id = $transactionId
            error_code = $rollbackErrorCode
            may_have_mutated = $true
        }
    }
    if ($cleanupFailed) {
        $completed = $false
        $errorResult = [ordered]@{
            schema_version = 'herizon.files.helper-error/v1'
            helper_session_id = $helperSessionId
            request_digest = $requestDigest
            transaction_id = $transactionId
            error_code = 'STAGING_CLEANUP_FAILED'
            may_have_mutated = $true
        }
    }
}
if ($completed) {
    Write-Protocol 'HERIZON_FILE_TX_CLOSED ' ([ordered]@{
        schema_version = 'herizon.files.helper-closed/v1'
        helper_session_id = $helperSessionId
        request_digest = $requestDigest
    })
} elseif ($null -ne $errorResult) {
    Write-Protocol 'HERIZON_FILE_TX_ERROR ' $errorResult
}
`.replace(/^[ \t]+/gm, "");
const FILE_TRANSACTION_SCRIPT_GZIP_B64 = gzipSync(
  Buffer.from(FILE_TRANSACTION_SCRIPT, "utf8"), { level: 9 }
).toString("base64");
const FILE_TRANSACTION_LOADER = String.raw`$b=[Convert]::FromBase64String($env:HERIZON_FILE_TX_SCRIPT_GZIP_B64);$m=[IO.MemoryStream]::new($b);$g=[IO.Compression.GzipStream]::new($m,[IO.Compression.CompressionMode]::Decompress);$r=[IO.StreamReader]::new($g,[Text.Encoding]::UTF8);& ([scriptblock]::Create($r.ReadToEnd()))`;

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

function sameFact(left: FileFact, right: FileFact): boolean {
  return left.sha256 === right.sha256 && left.bytes === right.bytes
    && left.mtime_ns === right.mtime_ns && left.file_identity === right.file_identity;
}

function checkpointContent(value: unknown, expected: FileFact): string {
  if (
    typeof value !== "string" || value.length > MAX_CHECKPOINT_BASE64_CHARS
  ) throw new FileTransactionContractError("Checkpoint content exceeds 1 MiB");
  const decoded = Buffer.from(value, "base64");
  if (decoded.byteLength > MAX_CHECKPOINT_BYTES) {
    throw new FileTransactionContractError("Checkpoint content exceeds 1 MiB");
  }
  if (
    decoded.byteLength !== expected.bytes
    || decoded.toString("base64") !== value
    || createHash("sha256").update(decoded).digest("hex") !== expected.sha256
  ) throw new FileTransactionContractError("Checkpoint content does not match the held source");
  return value;
}

function buildQuery(grant: FileTransactionExecutionGrant): Record<string, unknown> {
  const sourceRoot = grant.roots.find((root) => root.root_id === grant.request.source.root_id)!;
  const destination = grant.request.destination;
  const isEdit = grant.request.operation === "edit";
  const destinationRoot = isEdit ? sourceRoot
    : grant.roots.find((root) => root.root_id === destination!.root_id)!;
  const editBytes = isEdit ? Buffer.from(grant.request.edit!.new, "utf8") : null;
  return {
    schema_version: "herizon.files.helper-query/v1",
    transaction_id: grant.request.transaction_id,
    request_digest: grant.request_digest,
    operation: grant.request.operation,
    move_mode: grant.move_mode,
    expires_at: grant.expires_at,
    source_path: grant.source_path,
    destination_path: isEdit ? grant.source_path : grant.destination_path,
    destination_leaf: (isEdit ? grant.request.source.document_ref : destination!.document_ref).split("/").at(-1),
    destination_policy: isEdit ? null : destination!.policy,
    destination_precondition: isEdit || destination!.precondition.kind === "absent"
      ? null : destination!.precondition.file,
    source_root: sourceRoot,
    destination_root: destinationRoot,
    source_components: grant.source_components,
    destination_components: isEdit ? grant.source_components.slice(0, -1) : grant.destination_components,
    source_precondition: grant.request.source.precondition,
    maximum_bytes: isEdit ? MAX_EDIT_BYTES : 1_048_576,
    edit_new: editBytes === null ? null : {
      sha256: createHash("sha256").update(editBytes).digest("hex"),
      bytes: editBytes.byteLength
    }
  };
}

function boundedEnvironment(query: Record<string, unknown>): NodeJS.ProcessEnv {
  const json = JSON.stringify(query);
  const queryBytes = Buffer.byteLength(json, "utf8");
  if (queryBytes > MAX_QUERY_BYTES) {
    throw new FileTransactionContractError("File transaction helper query is too large");
  }
  const environment: NodeJS.ProcessEnv = {};
  for (const name of [
    "SystemDrive", "SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA", "ProgramData"
  ]) {
    const value = process.env[name];
    if (value) environment[name] = value;
  }
  const encodedCodeUnits = Math.ceil(queryBytes / 3) * 4;
  const environmentCodeUnits = Object.entries(environment).reduce(
    (total, [name, value]) => total + name.length + 1 + (value?.length ?? 0) + 1,
    1
  )
    + "HERIZON_FILE_TX_QUERY_B64".length + 1 + encodedCodeUnits + 1
    + "HERIZON_FILE_TX_SCRIPT_GZIP_B64".length + 1
    + FILE_TRANSACTION_SCRIPT_GZIP_B64.length + 1;
  if (environmentCodeUnits > WINDOWS_ENVIRONMENT_BLOCK_CODE_UNITS) {
    throw new FileTransactionContractError(
      "File transaction helper query exceeds the Windows environment block"
    );
  }
  environment.HERIZON_FILE_TX_QUERY_B64 = Buffer.from(json, "utf8").toString("base64");
  environment.HERIZON_FILE_TX_SCRIPT_GZIP_B64 = FILE_TRANSACTION_SCRIPT_GZIP_B64;
  return environment;
}

type LineReader = {
  next(timeoutMs: number, label: string): Promise<string>;
};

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
      fail(new FileTransactionContractError("File transaction helper output is too large"));
      return;
    }
    while (true) {
      const index = buffer.indexOf("\n");
      if (index < 0) break;
      const line = buffer.slice(0, index).replace(/\r$/, "");
      buffer = buffer.slice(index + 1);
      const waiter = waiters.shift();
      if (waiter) waiter.resolve(line); else lines.push(line);
      if (lines.length > 16) {
        fail(new FileTransactionContractError("File transaction helper emitted too many messages"));
        return;
      }
    }
  });
  child.once("error", () => fail(new FileTransactionContractError("File transaction helper failed")));
  child.once("close", () => fail(new FileTransactionContractError("File transaction helper exited")));
  return {
    next(timeoutMs, label) {
      if (lines.length) return Promise.resolve(lines.shift()!);
      if (terminalError) return Promise.reject(terminalError);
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
  grant: FileTransactionExecutionGrant,
  helperSessionId?: string
): Record<string, unknown> {
  if (line.startsWith(ERROR_PREFIX)) {
    const error = object(JSON.parse(line.slice(ERROR_PREFIX.length)), "File transaction helper error");
    exactKeys(error, [
      "schema_version", "helper_session_id", "request_digest", "transaction_id",
      "error_code", "may_have_mutated"
    ], "File transaction helper error");
    if (
      error.schema_version !== "herizon.files.helper-error/v1"
      || typeof error.helper_session_id !== "string" || !HELPER_ID.test(error.helper_session_id)
      || (helperSessionId !== undefined && error.helper_session_id !== helperSessionId)
      || error.request_digest !== grant.request_digest
      || error.transaction_id !== grant.request.transaction_id
      || typeof error.error_code !== "string"
      || !/^[A-Z][A-Z0-9_]{2,63}$/.test(error.error_code)
      || typeof error.may_have_mutated !== "boolean"
    ) throw new FileTransactionContractError("File transaction helper error evidence is invalid");
    throw new NativeFileTransactionError(
      `File transaction helper rejected the operation: ${error.error_code}`,
      error.error_code,
      error.may_have_mutated
    );
  }
  if (!line.startsWith(prefix)) throw new FileTransactionContractError(`${label} prefix is invalid`);
  return object(JSON.parse(line.slice(prefix.length)), label);
}

function parseReady(line: string, grant: FileTransactionExecutionGrant): string {
  const value = jsonAfterPrefix(
    line, READY_PREFIX, "File transaction helper ready message", grant
  );
  exactKeys(value, [
    "schema_version", "helper_session_id", "request_digest", "transaction_id", "operation"
  ], "File transaction helper ready message");
  if (
    value.schema_version !== "herizon.files.helper-ready/v1"
    || typeof value.helper_session_id !== "string" || !HELPER_ID.test(value.helper_session_id)
    || value.request_digest !== grant.request_digest
    || value.transaction_id !== grant.request.transaction_id
    || value.operation !== grant.request.operation
  ) throw new FileTransactionContractError("File transaction helper ready digest or lineage is invalid");
  return value.helper_session_id;
}

function parseStep(
  line: string,
  grant: FileTransactionExecutionGrant,
  helperSessionId: string,
  ordinal: number,
  stepKind: NativeFileTransactionStepKind
): NativeFileTransactionStepResult {
  const value = jsonAfterPrefix(
    line, STEP_PREFIX, "File transaction helper step message", grant, helperSessionId
  );
  exactKeys(value, [
    "schema_version", "helper_session_id", "request_digest", "transaction_id",
    "ordinal", "step_kind", "verification", "evidence",
    ...(["checkpoint_source", "checkpoint_destination"].includes(stepKind)
      ? ["content_base64"] : [])
  ], "File transaction helper step message");
  if (
    value.schema_version !== "herizon.files.helper-step-result/v1"
    || value.helper_session_id !== helperSessionId
    || value.request_digest !== grant.request_digest
    || value.transaction_id !== grant.request.transaction_id
    || value.ordinal !== ordinal || value.step_kind !== stepKind
    || value.verification !== "CONFIRMED"
  ) throw new FileTransactionContractError("File transaction helper step lineage is invalid");
  const evidence = object(value.evidence, "File transaction helper step evidence");
  const editStep = new Set<NativeFileTransactionStepKind>([
    "stage_edit", "park_source", "publish_edit", "remove_edit_backup"
  ]).has(stepKind);
  if (editStep) {
    exactKeys(evidence, ["source", "staged", "backup"], "File transaction helper step evidence");
    const source = evidence.source === null
      ? null : fact(evidence.source, "File transaction helper edit source");
    const staged = evidence.staged === null
      ? null : fact(evidence.staged, "File transaction helper edit stage");
    const backup = evidence.backup === null
      ? null : fact(evidence.backup, "File transaction helper edit backup");
    const original = grant.request.source.precondition;
    const editBytes = Buffer.from(grant.request.edit!.new, "utf8");
    const newContent = (item: FileFact | null) => item !== null
      && item.sha256 === createHash("sha256").update(editBytes).digest("hex")
      && item.bytes === editBytes.byteLength;
    const valid = stepKind === "stage_edit"
      ? source !== null && sameFact(source, original) && newContent(staged) && backup === null
      : stepKind === "park_source"
        ? source === null && newContent(staged) && backup !== null && sameFact(backup, original)
        : stepKind === "publish_edit"
          ? newContent(source) && staged === null && backup !== null && sameFact(backup, original)
          : newContent(source) && staged === null && backup === null;
    if (!valid) {
      throw new FileTransactionContractError(
        "File transaction helper edit evidence does not match its durable transition"
      );
    }
    return {
      ordinal, stepKind,
      evidence: { source, staged, backup }
    };
  }
  const destination = grant.request.destination;
  if (destination?.policy === "replace" && stepKind === "copy_stage") {
    exactKeys(evidence, ["source", "staged"],
      "File transaction helper replace copy-stage evidence");
    const sourceEvidence = fact(
      evidence.source, "File transaction helper replace copy-stage source"
    );
    const staged = fact(
      evidence.staged, "File transaction helper replace copy-stage staged"
    );
    const source = grant.request.source.precondition;
    if (
      !sameFact(sourceEvidence, source)
      || staged.sha256 !== source.sha256
      || staged.bytes !== source.bytes
    ) {
      throw new FileTransactionContractError(
        "File transaction helper replace copy stage does not bind its exact source content"
      );
    }
    return { ordinal, stepKind, evidence: { source: sourceEvidence, staged } };
  }
  const replaceStep = destination?.policy === "replace" && [
    "park_destination", "publish_destination", "rename_source", "remove_source"
  ].includes(stepKind);
  if (replaceStep) {
    exactKeys(evidence, ["source", "destination", "staged", "backup"],
      "File transaction helper replace evidence");
    const sourceEvidence = evidence.source === null ? null
      : fact(evidence.source, "File transaction helper replace source");
    const destinationEvidence = evidence.destination === null ? null
      : fact(evidence.destination, "File transaction helper replace destination");
    const staged = evidence.staged === null ? null
      : fact(evidence.staged, "File transaction helper replace stage");
    const backup = evidence.backup === null ? null
      : fact(evidence.backup, "File transaction helper replace backup");
    const source = grant.request.source.precondition;
    const destinationPreimage = destination.precondition.kind === "present"
      ? destination.precondition.file : null;
    const sourceContent = (item: FileFact | null) => item !== null
      && item.sha256 === source.sha256 && item.bytes === source.bytes;
    const valid = destinationPreimage !== null && backup !== null
      && sameFact(backup, destinationPreimage)
      && (stepKind === "park_destination"
        ? sourceEvidence !== null && sameFact(sourceEvidence, source)
          && destinationEvidence === null
          && (staged === null || sourceContent(staged))
        : stepKind === "rename_source"
          ? sourceEvidence === null && destinationEvidence !== null
            && sameFact(destinationEvidence, source) && staged === null
          : stepKind === "remove_source"
            ? sourceEvidence === null && sourceContent(destinationEvidence) && staged === null
            : sourceEvidence !== null && sameFact(sourceEvidence, source)
              && sourceContent(destinationEvidence) && staged === null);
    if (!valid) {
      throw new FileTransactionContractError(
        "File transaction helper replace evidence does not match its durable transition"
      );
    }
    return {
      ordinal, stepKind,
      evidence: {
        source: sourceEvidence, destination: destinationEvidence, staged, backup
      }
    };
  }
  if (stepKind === "validate_destination" || stepKind === "checkpoint_destination") {
    exactKeys(evidence, ["destination"], "File transaction helper destination evidence");
    const observed = fact(evidence.destination, "File transaction helper destination");
    const expected = destination?.precondition.kind === "present"
      ? destination.precondition.file : null;
    if (expected === null || !sameFact(observed, expected)) {
      throw new FileTransactionContractError("File transaction helper destination precondition changed");
    }
    const result: NativeFileTransactionStepResult = {
      ordinal, stepKind, evidence: { destination: observed }
    };
    if (stepKind === "checkpoint_destination") {
      result.contentBase64 = checkpointContent(value.content_base64, observed);
    }
    return result;
  }
  const evidenceKey = (stepKind === "validate_source" || stepKind === "checkpoint_source"
    || stepKind === "remove_source") ? "source"
    : stepKind === "copy_stage" ? "staged" : "destination";
  exactKeys(evidence, [evidenceKey], "File transaction helper step evidence");
  if (stepKind === "remove_source") {
    if (evidence.source !== null) {
      throw new FileTransactionContractError("File transaction helper removed source is not absent");
    }
    return { ordinal, stepKind, evidence: { source: null } };
  }
  const observed = fact(evidence[evidenceKey], `File transaction helper ${evidenceKey}`);
  const source = grant.request.source.precondition;
  if (
    observed.sha256 !== source.sha256
    || observed.bytes !== source.bytes
    || ((stepKind === "validate_source" || stepKind === "checkpoint_source" || stepKind === "rename_source")
      && !sameFact(observed, source))
  ) throw new FileTransactionContractError("File transaction helper step evidence does not match source");
  const result: NativeFileTransactionStepResult = {
    ordinal,
    stepKind,
    evidence: { [evidenceKey]: observed } as NativeFileTransactionEvidence
  };
  if (stepKind === "checkpoint_source") {
    result.contentBase64 = checkpointContent(value.content_base64, observed);
  }
  return result;
}

export async function startWindowsFileTransactionHelper(
  grant: FileTransactionExecutionGrant,
  options: {
    spawn?: SpawnAdapter;
    readyTimeoutMs?: number;
    stepTimeoutMs?: number;
    closeTimeoutMs?: number;
  } = {}
): Promise<WindowsFileTransactionHelperSession> {
  const spawn = options.spawn ?? (nodeSpawn as SpawnAdapter);
  const powershellPath = `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`;
  const environment = boundedEnvironment(buildQuery(grant));
  let child: ChildProcessWithoutNullStreams;
  try {
    child = spawn(powershellPath, [
      "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", FILE_TRANSACTION_LOADER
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
    throw new FileTransactionContractError("File transaction helper could not start");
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
      await reader.next(options.readyTimeoutMs ?? 15_000, "File transaction helper readiness"),
      grant
    );
  } catch (error) {
    child.stdin.end(); child.kill();
    throw error;
  }
  const expected = grant.request.operation === "edit"
    ? [
        "validate_source", "checkpoint_source", "stage_edit", "park_source",
        "publish_edit", "remove_edit_backup"
      ] as const
    : grant.request.operation === "copy"
    ? grant.request.destination!.policy === "replace"
      ? [
          "validate_source", "copy_stage", "validate_destination",
          "checkpoint_destination", "park_destination", "publish_destination"
        ] as const
      : ["validate_source", "copy_stage", "publish_destination"] as const
    : grant.request.operation === "move" && grant.move_mode === "saga"
      ? grant.request.destination!.policy === "replace"
        ? [
            "validate_source", "checkpoint_source", "copy_stage",
            "validate_destination", "checkpoint_destination", "park_destination",
            "publish_destination", "remove_source"
          ] as const
        : [
            "validate_source", "checkpoint_source", "copy_stage",
            "publish_destination", "remove_source"
          ] as const
      : grant.request.destination!.policy === "replace"
        ? [
            "validate_source", "checkpoint_source", "validate_destination",
            "checkpoint_destination", "park_destination", "rename_source"
          ] as const
        : ["validate_source", "checkpoint_source", "rename_source"] as const;
  let nextOrdinal = 0;
  let closed = false;
  let editStaged: FileFact | null = null;
  let editPublished: FileFact | null = null;
  return {
    helperSessionId,
    async runStep(ordinal, stepKind) {
      if (closed) throw new FileTransactionContractError("File transaction helper is closed");
      if (ordinal !== nextOrdinal || expected[ordinal] !== stepKind) {
        throw new FileTransactionContractError("File transaction helper step order is invalid");
      }
      const control = JSON.stringify({
        schema_version: "herizon.files.helper-step/v1",
        helper_session_id: helperSessionId,
        request_digest: grant.request_digest,
        ordinal,
        step_kind: stepKind
      });
      if (Buffer.byteLength(control, "utf8") > MAX_CONTROL_BYTES) {
        throw new FileTransactionContractError("File transaction helper control is too large");
      }
      const contentLines: string[] = [];
      if (stepKind === "stage_edit") {
        const content = Buffer.from(grant.request.edit!.new, "utf8");
        const chunks = Math.max(1, Math.ceil(content.byteLength / MAX_EDIT_CHUNK_BYTES));
        if (content.byteLength > MAX_EDIT_BYTES || chunks > MAX_EDIT_CHUNKS) {
          throw new FileTransactionContractError("Edit content exceeds the helper protocol bound");
        }
        const header = JSON.stringify({
          schema_version: "herizon.files.edit-content/v1",
          helper_session_id: helperSessionId,
          request_digest: grant.request_digest,
          ordinal,
          bytes: content.byteLength,
          sha256: createHash("sha256").update(content).digest("hex"),
          chunks
        });
        contentLines.push(header);
        for (let index = 0; index < chunks; index += 1) {
          const chunk = content.subarray(
            index * MAX_EDIT_CHUNK_BYTES,
            Math.min(content.byteLength, (index + 1) * MAX_EDIT_CHUNK_BYTES)
          );
          const line = JSON.stringify({
            schema_version: "herizon.files.edit-chunk/v1",
            helper_session_id: helperSessionId,
            request_digest: grant.request_digest,
            ordinal,
            index,
            content_base64: chunk.toString("base64")
          });
          if (line.length > 65_536) {
            throw new FileTransactionContractError("Edit chunk line exceeds the helper protocol bound");
          }
          contentLines.push(line);
        }
      }
      let dispatched = false;
      try {
        child.stdin.write(control + "\n");
        dispatched = true;
        for (const line of contentLines) child.stdin.write(line + "\n");
        const result = parseStep(
          await reader.next(options.stepTimeoutMs ?? 5000, "File transaction helper step"),
          grant, helperSessionId, ordinal, stepKind
        );
        if (stepKind === "stage_edit") {
          editStaged = (result.evidence as {
            staged: FileFact;
          }).staged;
        } else if (stepKind === "park_source") {
          const staged = (result.evidence as { staged: FileFact }).staged;
          if (editStaged === null || !sameFact(staged, editStaged)) {
            throw new FileTransactionContractError(
              "File transaction edit stage identity changed before source park"
            );
          }
        } else if (stepKind === "publish_edit") {
          const source = (result.evidence as { source: FileFact }).source;
          if (editStaged === null || !sameFact(source, editStaged)) {
            throw new FileTransactionContractError(
              "File transaction edit publish identity changed from its stage"
            );
          }
          editPublished = source;
        } else if (stepKind === "remove_edit_backup") {
          const source = (result.evidence as { source: FileFact }).source;
          if (editPublished === null || !sameFact(source, editPublished)) {
            throw new FileTransactionContractError(
              "File transaction edit source changed before backup removal"
            );
          }
        }
        nextOrdinal += 1;
        return result;
      } catch (error) {
        throw new NativeFileTransactionError(
          error instanceof Error
            ? error.message
            : "File transaction helper step outcome is uncertain",
          error instanceof NativeFileTransactionError
            ? error.errorCode
            : "HELPER_STEP_UNCERTAIN",
          dispatched
        );
      }
    },
    async close() {
      if (closed) return;
      closed = true;
      child.stdin.write(JSON.stringify({
        schema_version: nextOrdinal === expected.length
          ? "herizon.files.helper-close/v1"
          : "herizon.files.helper-abort/v1",
        helper_session_id: helperSessionId,
        request_digest: grant.request_digest
      }) + "\n");
      child.stdin.end();
      try {
        const value = jsonAfterPrefix(
          await reader.next(options.closeTimeoutMs ?? 2000, "File transaction helper close"),
          CLOSED_PREFIX, "File transaction helper closed message", grant, helperSessionId
        );
        exactKeys(value, [
          "schema_version", "helper_session_id", "request_digest"
        ], "File transaction helper closed message");
        if (
          value.schema_version !== "herizon.files.helper-closed/v1"
          || value.helper_session_id !== helperSessionId
          || value.request_digest !== grant.request_digest
        ) throw new FileTransactionContractError("File transaction helper close lineage is invalid");
      } catch (error) {
        child.kill();
        if (
          error instanceof NativeFileTransactionError
          && error.errorCode === "STAGING_CLEANUP_FAILED"
        ) throw error;
      }
    }
  };
}
