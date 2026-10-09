namespace Oversee.Core.Capture;

/// <summary>
/// An encoded screenshot, ready to upload.
/// </summary>
/// <remarks>
/// The digest is computed here rather than by the uploader, for two reasons.
/// The server verifies it, so every image needs one; and the spool stores
/// these on disk before anything uploads them, so computing it at encode time
/// means the bytes are hashed once, while they are already in memory, instead
/// of being read back off disk to hash them later.
/// </remarks>
/// <param name="Bytes">The encoded file.</param>
/// <param name="Width">Width after any resizing.</param>
/// <param name="Height">Height after any resizing.</param>
/// <param name="Format">Lowercase format name, as the server names it.</param>
/// <param name="Sha256">Lowercase hex digest of <paramref name="Bytes"/>.</param>
public sealed record EncodedImage(
    byte[] Bytes,
    int Width,
    int Height,
    string Format,
    string Sha256)
{
    public int ByteSize => Bytes.Length;

    public override string ToString() =>
        $"{Width}x{Height} {Format}, {ByteSize} bytes, {Sha256[..12]}…";
}
