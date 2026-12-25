pkgname=cloud-scraper
pkgver=0.6.0
pkgrel=1
pkgdesc="Export personal cloud data to local files"
arch=('any')
url='https://github.com/openFactory-ai/cloud-scraper'
license=('AGPL-3.0-only')
depends=('python>=3.11' 'python-gobject' 'gtk4' 'libadwaita' 'webkitgtk-6.0' 'libimobiledevice' 'usbmuxd'
         'python-requests' 'python-cryptography' 'python-keyring' 'openssh')
optdepends=('polkit: request permission to create ISO images'
            'squashfs-tools: package exports in ISO images'
            'libisoburn: rebuild ISO images with xorriso')
source=('@OPENFACTORY_SOURCE_ARCHIVE@')
sha256sums=('@OPENFACTORY_SOURCE_SHA256@')

package() {
    cd "$srcdir/${source[0]%.tar.gz}"
    bash setup.sh --package "$pkgdir"
}
