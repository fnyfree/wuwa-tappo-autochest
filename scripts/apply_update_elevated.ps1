# Elevated half of apply_update.ps1 (it starts this file with "Run as administrator").
# ASCII-only file. Everything reported here is also appended to tappo_update.log in the
# project root, because this window closes as soon as the work is done.
#
# Security: the installer path comes from the user-writable %TEMP%. Between the non-elevated
# half picking the file and this elevated half running it, the content could be swapped
# (TOCTOU). C:\Windows\Temp itself is also user-creatable (BUILTIN\Users get add-subdirectory
# rights), so a fixed staging folder there can be pre-created by a normal user (or made into
# a junction) and inherited ACLs would still let them drop DLLs next to the exe. Therefore:
#   1. create a RANDOM, exclusive staging directory under C:\Windows\Temp with an explicit
#      ACL that blocks inheritance and grants FullControl ONLY to Administrators/SYSTEM
#      (verified by SID after creation, and rejected if it turned out to be a reparse point);
#   2. copy the installer into it, and hash/verify THE COPY (never the original path);
#   3. verify a valid Authenticode signature whose publisher is the official one, matched on
#      an RDN-bounded SERIALNUMBER field of the cert subject (not a loose substring);
#   4. an optional -ExpectedSha256 pins the exact file.
# Any failure refuses to run anything, deletes the staging tree, and exits non-zero
# (2 = bad signature/publisher, 3 = hash mismatch, 4 = other error). The installer's own
# exit code and a 10-minute timeout are also propagated as failures.
param(
    [string]$Installer = '',
    [string]$Exe = '',
    [string]$ExpectedSha256 = ''
)

$ErrorActionPreference = 'Stop'
if (-not $Exe) { $Exe = Join-Path $env:ProgramFiles 'WuwaTappo\WuwaTappo.exe' }
$log = Join-Path (Split-Path -Parent $PSScriptRoot) 'tappo_update.log'
# Official publisher of WuwaTappo (verified against the Authenticode certificate that signs
# the installed WuwaTappo.exe): Guangzhou Kuro Digital Realm Technology Co., Ltd. The cert
# subject's SERIALNUMBER RDN carries the organization's registration code - stable when the
# certificate is renewed, and ASCII, so it is what we match on (anchored, never a substring).
$PublisherOrgSerials = @('91440101MA5D705G95')
$AdminSid = 'S-1-5-32-544'
$SystemSid = 'S-1-5-18'
# P/Invoke for atomic exclusive directory creation with an explicit security descriptor:
# .NET's Directory.CreateDirectory happily returns a pre-existing directory; CreateDirectoryW
# fails with ERROR_ALREADY_EXISTS instead - exactly the exclusivity the staging needs.
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class NativeDir {
    [StructLayout(LayoutKind.Sequential)]
    public struct SECURITY_ATTRIBUTES {
        public int nLength;
        public IntPtr lpSecurityDescriptor;
        public bool bInheritHandle;
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool CreateDirectoryW(string lpPathName, ref SECURITY_ATTRIBUTES lpSecurityAttributes);
}

// Structural parser for X.501 certificate subject names: walks the DER bytes and returns
// every RDN as an exact "oid=value" pair. Unlike any string matching on Subject (or its
// Format($true) rendering), a CN value that contains commas, quotes or even NEWLINES with
// a forged "SERIALNUMBER=..." text can never masquerade as an RDN of another type: an RDN
// only counts when the ASN.1 structure says its type really is that OID.
public static class SubjectParser {
    public static string[] RdnPairs(byte[] der) {
        var pairs = new List<string>();
        try {
            int i = 0;
            if (der == null || der.Length < 2 || der[i] != 0x30) return pairs.ToArray();
            i++;
            int nameLen = ReadLen(der, ref i);                  // read the length FIRST, then
            int nameEnd = i + nameLen;                          // add: "i + ReadLen(ref i)"
            while (i < nameEnd) {                               // would capture the OLD i (off
                if (der[i] != 0x31) break;                      // by the length-byte count)
                i++;
                int setLen = ReadLen(der, ref i);
                int setEnd = i + setLen;
                while (i < setEnd) {
                    if (der[i] != 0x30) { i = setEnd; break; }  // SET / SEQUENCE structure
                    i++;
                    int atvLen = ReadLen(der, ref i);
                    int atvEnd = i + atvLen;
                    if (i < atvEnd && der[i] == 0x06) {         // OID = the attribute type
                        i++;
                        int oidLen = ReadLen(der, ref i);
                        string oid = ReadOid(der, i, oidLen);
                        i += oidLen;
                        if (i < atvEnd) {
                            int tag = der[i];
                            i++;
                            int valLen = ReadLen(der, ref i);
                            string value = ReadValue(der, i, valLen, tag);
                            i += valLen;
                            pairs.Add(oid + "=" + value);
                        }
                    }
                    i = atvEnd;                                 // skip any padding/unknown tail
                }
                i = setEnd;
            }
        } catch {
            // malformed DER: return whatever was parsed so far; the caller only ever
            // accepts exact matches, never wildcards
        }
        return pairs.ToArray();
    }

    private static int ReadLen(byte[] d, ref int i) {
        int l = d[i]; i++;
        if ((l & 0x80) != 0) {
            int n = l & 0x7F;
            l = 0;
            for (int k = 0; k < n; k++) { l = (l << 8) + (int)d[i]; i++; }
        }
        return l;
    }

    private static string ReadOid(byte[] d, int start, int len) {
        var oid = new StringBuilder();
        oid.Append(d[start] / 40).Append('.').Append(d[start] % 40);
        for (int k = 1; k < len; ) {
            long v = 0;
            while (k < len) {
                int b = d[start + k] & 0xFF;
                v = (v << 7) + (long)(b & 0x7F);   // base-128 accumulate: "+" avoids the
                k++;                               // sign-extension pitfall of "|"
                if ((b & 0x80) == 0) break;
            }
            oid.Append('.').Append(v);
        }
        return oid.ToString();
    }

    private static string ReadValue(byte[] d, int start, int len, int tag) {
        switch (tag) {
            case 0x0C: return Encoding.UTF8.GetString(d, start, len);              // UTF8String
            case 0x13: case 0x16: return Encoding.ASCII.GetString(d, start, len);  // Printable/IA5
            case 0x1E: return Encoding.BigEndianUnicode.GetString(d, start,
                (len / 2) * 2);                                                     // BMPString
            default:    return Encoding.UTF8.GetString(d, start, len);              // best effort
        }
    }
}
'@
$ExitOk = 0
$ExitBadSignature = 2
$ExitBadHash = 3
$ExitError = 4

function Say([string]$msg) {
    $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  ' + $msg
    Write-Host $line
    Add-Content -Path $log -Value $line -Encoding UTF8
}

function Stop-Tappo {
    # Idempotent by design: both taskkill calls are allowed to find nothing. In Windows
    # PowerShell 5.1 with $ErrorActionPreference = 'Stop', a native command writing to
    # stderr through a redirection (2>$null) is promoted to a TERMINATING RemoteException -
    # which would abort the whole update just because the process had already exited. The
    # function-scoped preference below does not leak out; the script stays 'Stop' elsewhere.
    $ErrorActionPreference = 'Continue'
    taskkill /IM WuwaTappo.exe 2>$null | Out-Null       # gentle first: lets the app flush its state
    Start-Sleep -Seconds 3
    taskkill /F /IM WuwaTappo.exe 2>$null | Out-Null    # already gone? fine, that was the goal
    Start-Sleep -Seconds 2
}

# Random staging directory, created ATOMICALLY AND EXCLUSIVELY via CreateDirectoryW with a
# restrictive explicit DACL (fails with ERROR_ALREADY_EXISTS if the path is taken - no
# Test-Path-then-create gap), then audited in full. Returns its path; throws on anything
# unexpected (pre-existing path, reparse point, inherited rules, any non-admin ACE).
function New-ProtectedStaging {
    $parent = Join-Path $env:windir 'Temp'
    $dir = Join-Path $parent ('WuwaTappoUpdate-' + [guid]::NewGuid().ToString('N'))
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)         # block inheritance from C:\Windows\Temp
    foreach ($sidValue in @($AdminSid, $SystemSid)) {
        $sid = New-Object System.Security.Principal.SecurityIdentifier($sidValue)
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
            $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    $sd = $acl.GetSecurityDescriptorBinaryForm()
    $ptr = [System.Runtime.InteropServices.Marshal]::AllocHGlobal($sd.Length)
    try {
        [System.Runtime.InteropServices.Marshal]::Copy($sd, 0, $ptr, $sd.Length)
        $sa = New-Object NativeDir+SECURITY_ATTRIBUTES
        $sa.nLength = [System.Runtime.InteropServices.Marshal]::SizeOf($sa)
        $sa.lpSecurityDescriptor = $ptr
        $ok = [NativeDir]::CreateDirectoryW($dir, [ref]$sa)
        if (-not $ok) {
            $err = [System.Runtime.InteropServices.Marshal]::GetLastWin32Error()
            throw ('CreateDirectoryW failed (win32 error ' + $err + ')')
        }
    } finally {
        [System.Runtime.InteropServices.Marshal]::FreeHGlobal($ptr)
    }
    # Audit what actually landed on disk: no reparse point, inheritance really blocked, and
    # not a single Allow ACE for anyone other than Administrators/SYSTEM (checks every
    # right - write, modify, create-subdirectory, change-permissions, take-ownership...).
    $item = Get-Item -LiteralPath $dir -Force
    if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        throw 'staging directory is a reparse point (junction/symlink)'
    }
    $onDisk = Get-Acl -LiteralPath $dir
    if (-not $onDisk.AreAccessRulesProtected) {
        throw 'staging directory ACL still inherits from its parent'
    }
    foreach ($acc in $onDisk.Access) {
        if ($acc.AccessControlType -ne 'Allow') { continue }
        try {
            $sid = $acc.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
        } catch { throw ('cannot resolve ACL identity ' + $acc.IdentityReference) }
        if ($sid -ne $AdminSid -and $sid -ne $SystemSid) {
            throw ('staging directory ACL grants ' + $acc.FileSystemRights + ' to ' + $acc.IdentityReference)
        }
    }
    return $dir
}

# Verify the staged copy. Returns $null when acceptable, otherwise @(exitCode, reason).
function Test-Installer([string]$file) {
    $sig = Get-AuthenticodeSignature -LiteralPath $file
    if ($sig.Status -ne 'Valid') {
        return @($ExitBadSignature, ('Authenticode signature is not Valid (Status=' + $sig.Status + ')'))
    }
    $subject = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' }
    $publisherOk = $false
    if ($sig.SignerCertificate) {
        # Parse the subject from its DER bytes and accept ONLY an exact structural RDN whose
        # type is OID 2.5.4.5 (serialNumber) and whose value is exactly the expected serial.
        # No string form of the subject is ever matched, so a CN value containing newlines,
        # quotes or a forged "SERIALNUMBER=..." text cannot produce a 2.5.4.5 RDN and can
        # never pass.
        $rdnPairs = [SubjectParser]::RdnPairs($sig.SignerCertificate.SubjectName.RawData)
        foreach ($serial in $PublisherOrgSerials) {
            $wanted = '2.5.4.5=' + $serial
            foreach ($pair in $rdnPairs) {
                if ($pair -eq $wanted) { $publisherOk = $true }
            }
        }
    }
    if (-not $publisherOk) {
        return @($ExitBadSignature, ('signer is not the official publisher, subject: ' + $subject))
    }
    if ($ExpectedSha256) {
        $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
        if ($hash -ne ($ExpectedSha256 -replace '-', '')) {
            return @($ExitBadHash, ('SHA-256 mismatch: file is ' + $hash))
        }
    }
    return $null
}

try {
    Say '=== apply_update (elevated) ==='
    Say 'Closing WuwaTappo...'
    Stop-Tappo
    # the stuck installer window holds the app's debug port (it inherited the env var); close it
    Get-Process | Where-Object { $_.ProcessName -like 'Wuwa Tappo*installer*' } | ForEach-Object {
        Say ('Closing installer window PID ' + $_.Id)
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }
    if ($Installer) {
        if (-not (Test-Path -LiteralPath $Installer -PathType Leaf)) {
            Say ('[REFUSED] Installer not found (or not a file): ' + $Installer)
            exit $ExitError
        }
        $staging = New-ProtectedStaging
        $staged = Join-Path $staging 'installer.exe'
        try {
            Say ('Installer to apply: ' + $Installer)
            Copy-Item -LiteralPath $Installer -Destination $staged -Force
            Say ('Staged into admin-only random folder: ' + $staged)
            Say ('SHA-256 of the staged copy: ' + (Get-FileHash -LiteralPath $staged -Algorithm SHA256).Hash)
            $verdict = Test-Installer $staged
            if ($verdict) {
                Say ('[REFUSED] ' + $verdict[1] + ' - refusing to run it; nothing was executed.')
                exit $verdict[0]
            }
            Say 'Signature/publisher check passed on the staged copy.'
            # Same switches Tappo itself uses when it launches the installer: /P progress UI,
            # /UPDATE, /OTAEXE the app to relaunch, /ARGS. No /S here: silent mode leaves a
            # ghost window.
            $installerArgs = '/P /UPDATE /OTAEXE="' + $Exe + '" /ARGS'
            $p = Start-Process -FilePath $staged -ArgumentList $installerArgs -WorkingDirectory $staging -PassThru
            if ($p.WaitForExit(600000)) {
                Say ('Installer finished, exit code ' + $p.ExitCode)
                if ($p.ExitCode -ne 0) {
                    Say ('[FAILED] The installer itself reported failure code ' + $p.ExitCode + '.')
                    Say 'Closing the admin-rights WuwaTappo relaunched by the installer...'
                    Stop-Tappo
                    exit $p.ExitCode
                }
            } else {
                Say '[FAILED] Installer still running after 10 minutes; leaving its window open.'
                exit $ExitError
            }
            # the installer relaunches Tappo with admin rights (inherited); the daemon can
            # neither close nor attach to that instance - so close it while we are elevated
            Say 'Closing the admin-rights WuwaTappo relaunched by the installer...'
            Stop-Tappo
        }
        finally {
            # single-use staging tree: remove on every path (success, refusal, error). If the
            # installer is somehow still running from it, the removal of its exe fails and is
            # ignored - the random dir stays admin-only.
            Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
            Say ('Removed staging folder: ' + $staging)
        }
    }
    Say 'Elevated part done.'
    exit $ExitOk
} catch {
    Say ('[ERROR] ' + $_.Exception.Message)
    Say 'Nothing further was executed.'
    exit $ExitError
}
