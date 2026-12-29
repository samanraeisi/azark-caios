use std::path::PathBuf;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let protoc_path = protoc_bin_vendored::protoc_bin_path()?;
    std::env::set_var("PROTOC", protoc_path);

    let manifest_dir = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR")?);
    let proto_dir = manifest_dir.join("../../proto");
    let proto_file = proto_dir.join("azark_cognitive.proto");

    println!("cargo:rerun-if-changed={}", proto_file.display());
    tonic_build::configure().compile_protos(&[proto_file], &[proto_dir])?;
    Ok(())
}
